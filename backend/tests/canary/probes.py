"""How the canary scan calls every endpoint.

Endpoints are (method, path) pairs: API operations as the OpenAPI schema spells them
(`/api/entries/{entry_id}`), other pages as `/` + the URL pattern. Adding an endpoint
means adding a probe here (or an allow-list reason); otherwise
`test_every_endpoint_is_probed_or_allowlisted` fails — including a new method on an API
path that already has a probe. Django pages (non-API) are listed as GET only: a page
that also accepts POST needs a hand-written probe or an allow-list entry for it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path

from django.db.models import Model
from django.utils import timezone

from apps.collection.models import Collection, CollectionItem
from apps.feed.models import Article, Item, Source
from apps.fiction.models import Fiction
from apps.film.models import Episode, Film
from apps.finance.models import Category, LedgerEntry, Wallet
from apps.knowledge.models import Note
from apps.location.admin_units import read_units
from apps.location.models import Place
from apps.media.models import Media
from apps.media.tests.factories import picture_bytes, private_picture
from apps.people.models import (
    Account,
    Credit,
    FollowDecision,
    Person,
    Platform,
    Relationship,
)
from apps.portability.exporters import EXPORTERS
from apps.reader.models import Page
from apps.vault.models import Entry, EntryName, Tag
from tests.canary.factory import (
    CANARY,
    PRIVATE_EXTERNAL_ID,
    PRIVATE_FACEBOOK_ID,
    PRIVATE_HANDLE,
    PRIVATE_LINK,
    TRASHED_EXTERNAL_ID,
)

# Replaced (in the path and the body) by every PRIVATE id, every PUBLIC id and an id that
# matches nothing.
ID = "{id}"
# The seeded "Cổ Trang" tag (fixed id, migration vault 0007); the factory tags notes with it.
SHARED_TAG_ID = "01a21261-aef7-76da-9745-152c72905837"
NAME = "{name}"  # in a body: replaced by every PRIVATE name (which contains the canary)
PUBLIC_ENTRY = "{public_entry}"  # one fixed PUBLIC entry (a path's second id)
PUBLIC_PERSON = "{public_person}"  # one fixed PUBLIC person (path or body)
PUBLIC_WORK = "{public_work}"  # one fixed PUBLIC story (path or body)
PUBLIC_COLLECTION = "{public_collection}"  # one fixed PUBLIC collection (path)
PRIVATE_WALLET = "{private_wallet}"  # one fixed PRIVATE source wallet in a ledger POST


def _reference_id(collection: str, code: str) -> str:
    """A fixed reference row (reference_data.json)."""
    path = Path(__file__).resolve().parents[2] / "apps/vault/reference_data.json"
    rows = json.loads(path.read_text(encoding="utf-8"))[collection]
    found: str = next(row["id"] for row in rows if row["code"] == code)
    return found


VIETNAM_ID = _reference_id("countries", "VN")  # the PRIVATE comic is from here
JAPAN_ID = _reference_id("countries", "JP")  # the PRIVATE animated series is from here
VND_ID = _reference_id("currencies", "VND")
LAM_DONG_ID = next(row["id"] for row in read_units()["provinces"] if row["code"] == "68")


@dataclass(frozen=True, kw_only=True)
class Probe:
    endpoint: tuple[str, str]  # (METHOD, path as listed by the schema / URL resolver)
    path: str  # what to request; may contain ID
    # Required on purpose: a data endpoint must show PRIVATE data in PRIVATE mode
    # (positive control), otherwise the scan proves nothing for it.
    returns_data: bool
    body: str | None = None  # JSON for unsafe methods; may contain NAME
    multipart_files: tuple[tuple[str, str, bytes], ...] = ()  # field, filename, raw bytes
    # JSON keys left out of the "same answer with and without PRIVATE rows" check, with
    # the reason in a comment next to the probe. Everything else must stay identical.
    differential_ignore: tuple[str, ...] = ()
    leaky: bool = False  # deliberately wrong; only the self-test uses it
    # A write: each request runs in a savepoint that is rolled back, so every probe sees
    # the same fixtures.
    mutates: bool = False
    # Also in the differential check when `returns_data` is False: an endpoint that by
    # design shows no PRIVATE data (no positive control) but must not change with it.
    differential: bool = False
    # Text responses: parts matching one of these patterns are masked in the differential
    # check (the export's time), with the reason next to the probe.
    differential_masks: tuple[str, ...] = ()
    # Models this probe reads by id. Their ids are all sent; of every other model one
    # PRIVATE id (`scan.sample_ids`) and the unknown id. Empty: every id (the default).
    targets: tuple[type[Model], ...] = ()
    # The answer repeats the body's "text" in its `prefill` (the quick check): those
    # prefill values read from the paste are blanked before scanning, nothing else.
    echoes_input: bool = False


# Keys of the quick check that differ by design with hidden matches (privacy.md → Dedup).
CHECK_BY_DESIGN = ("private_exact", "private_similar", "message", "prefill")
TIKTOK_ID = "01a21afd-4d77-7357-b526-cc329088ca3b"  # seeded (fixed id, people 0003)
NEW_ACCOUNT = {"names": [{"text": "synthetic", "language": "vi"}], "platform": TIKTOK_ID}

EXPORT_MODULES = tuple(exporter.module for exporter in EXPORTERS.all())

# The exact bytes authorize only the fixed duplicate message. The differential
# check for this probe compares the specified 400 and 201 in test_canary.py.
PRIVATE_IMAGE_DUPLICATE = Probe(
    endpoint=("POST", "/api/media"),
    path="/api/media",
    body=json.dumps({"entry": PUBLIC_ENTRY}),
    multipart_files=(("files", "probe.png", private_picture()),),
    returns_data=False,
    mutates=True,
)

ASSISTANT_SEARCH = ("POST", "/api/assistant/search")
ASSISTANT_MEANING = Probe(
    endpoint=ASSISTANT_SEARCH,
    path=ASSISTANT_SEARCH[1],
    body=json.dumps({"text": "quartz"}),
    returns_data=True,
)
ASSISTANT_ENTRY_WORDS = [
    Probe(
        endpoint=ASSISTANT_SEARCH,
        path=ASSISTANT_SEARCH[1],
        body=json.dumps({"text": word, "scope": kind}),
        returns_data=True,
    )
    for kind in ("fiction.fiction", "film.film", "location.place")
    for word in ("reticentname", "Beside", "reticentreview")
]

ANSWER_PATH = "/api/assistant/answers"
ANSWER_ID = "{answer_id}"
# IDs and wall-clock times vary on each ask. Sources, text and status still compare.
_ANSWER_VOLATILE = ("id", "elapsed_seconds")
_ANSWER_TIME = (r"Xong sau [0-9]+ giây",)
ASSISTANT_ANSWER = Probe(
    endpoint=("POST", ANSWER_PATH),
    path=ANSWER_PATH,
    body=json.dumps({"question": CANARY}),
    returns_data=True,
    mutates=True,
    differential_ignore=_ANSWER_VOLATILE,
    differential_masks=_ANSWER_TIME,
)
ASSISTANT_PAGE_ANSWER = Probe(
    endpoint=("POST", ANSWER_PATH),
    path=ANSWER_PATH,
    body=json.dumps({"question": "quartz", "page_id": ID}),
    returns_data=True,
    mutates=True,
    targets=(Page,),
    differential_ignore=_ANSWER_VOLATILE,
    differential_masks=_ANSWER_TIME,
)
ASSISTANT_ANSWER_LIST = Probe(endpoint=("GET", ANSWER_PATH), path=ANSWER_PATH, returns_data=True)
ASSISTANT_ANSWER_ACTIONS = (
    Probe(
        endpoint=("GET", f"{ANSWER_PATH}/{{id}}"),
        path=f"{ANSWER_PATH}/{ANSWER_ID}",
        returns_data=True,
        differential_ignore=_ANSWER_VOLATILE,
        differential_masks=_ANSWER_TIME,
    ),
    Probe(
        endpoint=("POST", f"{ANSWER_PATH}/{{id}}/stop"),
        path=f"{ANSWER_PATH}/{ANSWER_ID}/stop",
        returns_data=True,
        mutates=True,
        differential_ignore=_ANSWER_VOLATILE,
        differential_masks=_ANSWER_TIME,
    ),
)
ASSISTANT_ANSWER_PROBES = (
    ASSISTANT_ANSWER,
    ASSISTANT_PAGE_ANSWER,
    ASSISTANT_ANSWER_LIST,
    *ASSISTANT_ANSWER_ACTIONS,
)

PROBES = [
    Probe(
        endpoint=("POST", "/api/assistant/search"),
        path="/api/assistant/search",
        body=json.dumps({"text": CANARY}),
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/assistant/search"),
        path="/api/assistant/search",
        body=json.dumps({"text": NAME}),
        returns_data=True,
    ),
    ASSISTANT_MEANING,
    *ASSISTANT_ENTRY_WORDS,
    *ASSISTANT_ANSWER_PROBES,
    # Ideaverse is PUBLIC in the canary. Lookup tests exercise chapters from a PRIVATE source.
    Probe(
        endpoint=("GET", "/api/assistant/pages/{page_id}/lookup"),
        path=f"/api/assistant/pages/{ID}/lookup",
        returns_data=True,
        targets=(Page,),
    ),
    Probe(endpoint=("GET", "/api/reader/tree"), path="/api/reader/tree", returns_data=True),
    Probe(
        endpoint=("GET", "/api/reader/pages/{page_id}"),
        path=f"/api/reader/pages/{ID}",
        returns_data=True,
        targets=(Page,),
    ),
    Probe(
        endpoint=("GET", "/api/media"),
        path=f"/api/media?entry={ID}",
        returns_data=True,
        targets=(Entry,),
    ),
    Probe(
        endpoint=("POST", "/api/media"),
        path="/api/media",
        body=json.dumps({"entry": ID}),
        multipart_files=(("files", "probe.png", picture_bytes(color="blue")),),
        returns_data=False,
        mutates=True,
    ),
    PRIVATE_IMAGE_DUPLICATE,
    Probe(
        endpoint=("PATCH", "/api/media/{media_id}"),
        path=f"/api/media/{ID}",
        body='{"is_primary": false}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/media/{media_id}"),
        path=f"/api/media/{ID}",
        body='{"is_private": true}',
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/media/{media_id}"),
        path=f"/api/media/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    *(
        Probe(
            endpoint=("GET", f"/api/media/{{media_id}}/{kind}"),
            path=f"/api/media/{ID}/{kind}",
            returns_data=True,
        )
        for kind in ("file", "small")
    ),
    Probe(endpoint=("GET", "/api/entries"), path="/api/entries", returns_data=True),
    Probe(
        endpoint=("GET", "/api/entries/{entry_id}"), path=f"/api/entries/{ID}", returns_data=True
    ),
    Probe(
        endpoint=("GET", "/api/entries"), path=f"/api/entries?tags={ID}", returns_data=True
    ),  # tag filter: every id goes through it, including the PRIVATE-only tag's id
    Probe(
        endpoint=("GET", "/api/entries"),
        path=f"/api/entries?tags={SHARED_TAG_ID}&tags={ID}",
        returns_data=True,
    ),  # AND filter: the seeded "Cổ Trang" (PUBLIC and PRIVATE notes have it) plus each id
    Probe(endpoint=("GET", "/api/tags"), path="/api/tags", returns_data=True),
    # Trash: the list, and every write on every id (live, trashed, child, unknown).
    Probe(endpoint=("GET", "/api/trash"), path="/api/trash", returns_data=True),
    Probe(
        endpoint=("POST", "/api/entries/{entry_id}/trash"),
        path=f"/api/entries/{ID}/trash",
        returns_data=True,
        mutates=True,
        differential_ignore=("deleted_at",),  # the time of this request, not data
    ),
    Probe(
        endpoint=("POST", "/api/trash/{entry_id}/restore"),
        path=f"/api/trash/{ID}/restore",
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/trash/{entry_id}"),
        path=f"/api/trash/{ID}",
        returns_data=False,  # 204 or 404, never a body
        mutates=True,
        differential=True,  # a PRIVATE row must not change the answer (409, 500…)
    ),
    Probe(
        endpoint=("POST", "/api/trash/empty"),
        path="/api/trash/empty",
        returns_data=False,  # 204, never a body or a count
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("GET", "/api/entries/{entry_id}/tags"),
        path=f"/api/entries/{ID}/tags",
        returns_data=True,
    ),
    Probe(
        endpoint=("GET", "/api/entries/{entry_id}/names"),
        path=f"/api/entries/{ID}/names",
        returns_data=True,
    ),
    # Dedup: by design (brief §4.3) PUBLIC mode may say that *some* private entry has the
    # name (private_exact / private_similar / message); the match lists must not change.
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "all_kinds": true}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "canarytest.canarynote"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "film.film"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "fiction.fiction"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    # Search: every PRIVATE name (and the PRIVATE-only tag's name) as the query, plus a
    # query every note matches, so the differential check sees PUBLIC results that
    # PRIVATE notes compete with (groups, counts, `more`, order).
    Probe(
        endpoint=("POST", "/api/search"),
        path="/api/search",
        body='{"text": "' + NAME + '"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/search"),
        path="/api/search",
        body='{"text": "' + NAME + '", "tags": ["' + SHARED_TAG_ID + '"]}',
        returns_data=True,
    ),
    # Queries PUBLIC and PRIVATE notes both match: words with the shared tag, an
    # unfinished last word, and CJK by substring (short: instr; three or more: trigram).
    *(
        Probe(
            endpoint=("POST", "/api/search"),
            path="/api/search",
            body=body,
            returns_data=True,
        )
        for body in (
            '{"text": "synthetic note", "tags": ["' + SHARED_TAG_ID + '"]}',
            '{"text": "synthetic no"}',
            '{"text": "花园"}',
            '{"text": "花园日"}',
            '{"text": "synthetic body"}',
            '{"text": "synthetic film review"}',  # a film's own document text
        )
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "' + NAME + '", "module": "canarytest"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "' + NAME + '", "module": "canarytest", "tags": ["' + SHARED_TAG_ID + '"]}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic", "module": "canarytest", "limit": 50, "offset": 1}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "花园日", "module": "canarytest"}',
        returns_data=True,
    ),
    # Ids in a body: every id as a tag filter (a hidden tag answers like an unknown one).
    Probe(
        endpoint=("POST", "/api/search"),
        path="/api/search",
        body='{"text": "synthetic", "tags": ["' + ID + '"]}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic", "module": "canarytest", "tags": ["' + ID + '"]}',
        returns_data=True,
    ),
    # Writes on any entry's names, tags, rating and favourite.
    Probe(
        endpoint=("POST", "/api/entries/{entry_id}/names"),
        path=f"/api/entries/{ID}/names",
        body='{"text": "synthetic alias", "language": "vi"}',
        returns_data=False,  # answers the new name (no canary), with a new id every time
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/names/{name_id}"),
        path=f"/api/names/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/names/{name_id}/primary"),
        path=f"/api/names/{ID}/primary",
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PUT", "/api/entries/{entry_id}/tags/{tag_id}"),
        path=f"/api/entries/{ID}/tags/{SHARED_TAG_ID}",
        returns_data=False,  # 204 or 404
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("PUT", "/api/entries/{entry_id}/tags/{tag_id}"),
        path=f"/api/entries/{PUBLIC_ENTRY}/tags/{ID}",  # every id as the tag
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/entries/{entry_id}/tags/{tag_id}"),
        path=f"/api/entries/{ID}/tags/{SHARED_TAG_ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("GET", "/api/entries/{entry_id}/sensitivity"),
        path=f"/api/entries/{ID}/sensitivity",
        returns_data=False,  # booleans and enum names only; 404 for every id in PUBLIC mode
        differential=True,
    ),
    Probe(
        endpoint=("PUT", "/api/entries/{entry_id}/sensitivity"),
        path=f"/api/entries/{ID}/sensitivity",
        body='{"nsfw": false, "override": "PUBLIC"}',  # would SHOW a PRIVATE entry if reached
        returns_data=False,  # a bare 204 or 404
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("PUT", "/api/entries/{entry_id}/sensitivity"),
        path=f"/api/entries/{ID}/sensitivity",
        body='{"nsfw": true}',  # the hide that PUBLIC mode may do: PRIVATE rows stay untouched
        returns_data=False,  # a bare 204 or 404
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("PUT", "/api/entries/{entry_id}/rating"),
        path=f"/api/entries/{ID}/rating",
        body='{"rating": 1}',  # a PUBLIC conditional note would turn PRIVATE: refused
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PUT", "/api/entries/{entry_id}/favorite"),
        path=f"/api/entries/{ID}/favorite",
        body='{"favorite": true}',
        returns_data=True,
        mutates=True,
    ),
    # Fiction: lists (with every id as a tag filter, and each filter), detail, writes.
    Probe(endpoint=("GET", "/api/fiction"), path="/api/fiction", returns_data=True),
    Probe(
        endpoint=("GET", "/api/fiction"), path="/api/fiction?status=in_progress", returns_data=True
    ),
    Probe(endpoint=("GET", "/api/fiction"), path="/api/fiction?format=comic", returns_data=True),
    Probe(
        endpoint=("GET", "/api/fiction"),
        path=f"/api/fiction?country={VIETNAM_ID}",
        returns_data=True,
    ),
    Probe(endpoint=("GET", "/api/fiction"), path=f"/api/fiction?tags={ID}", returns_data=True),
    Probe(
        endpoint=("GET", "/api/fiction/{entry_id}"), path=f"/api/fiction/{ID}", returns_data=True
    ),
    Probe(
        endpoint=("PATCH", "/api/fiction/{entry_id}"),
        path=f"/api/fiction/{ID}",
        body='{"progress": "synthetic"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/fiction"),
        path="/api/fiction",
        body='{"names": [{"text": "synthetic new story", "language": "vi"}], "format": "text"}',
        returns_data=False,  # the new story is PUBLIC; its new id differs on every call
        mutates=True,
    ),
    *(
        Probe(
            endpoint=("POST", "/api/fiction"),
            path="/api/fiction",
            body=json.dumps(
                {
                    "names": [{"text": f"Synthetic new story {CANARY}", "language": "vi"}],
                    "format": "text",
                    **sensitivity,
                }
            ),
            returns_data=True,  # refused in PUBLIC mode; created with canary in PRIVATE mode
            mutates=True,
        )
        for sensitivity in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "' + NAME + '", "module": "fiction"}',
        returns_data=True,
    ),
    # Every story matches these (by author and review text, with the shared tag).
    *(
        Probe(
            endpoint=("POST", "/api/search/module"),
            path="/api/search/module",
            body=body,
            returns_data=True,
        )
        for body in (
            '{"text": "synthetic review", "module": "fiction"}',
            '{"text": "synthetic review", "module": "fiction", "tags": ["' + SHARED_TAG_ID + '"]}',
        )
    ),
    # Film: lists (with every id as a tag filter, and each filter), detail, writes, and
    # the episode list on every id (films, episodes, names and the rest).
    *(
        Probe(endpoint=("GET", "/api/film"), path=f"/api/film{query}", returns_data=True)
        for query in (
            "",
            "?status=in_progress",
            "?format=series",
            "?style=animation",
            f"?country={JAPAN_ID}",
            f"?tags={ID}",
            "?adapted=true",  # PRIVATE mode: the film adapted from the PRIVATE story
            "?adapted=false",
        )
    ),
    Probe(endpoint=("GET", "/api/film/{entry_id}"), path=f"/api/film/{ID}", returns_data=True),
    Probe(
        endpoint=("PATCH", "/api/film/{entry_id}"),
        path=f"/api/film/{ID}",
        body='{"progress": "synthetic"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/film"),
        path="/api/film",
        body=(
            '{"names": [{"text": "synthetic new film", "language": "vi"}], "format": "movie",'
            ' "style": "other"}'
        ),
        returns_data=False,  # the new film is PUBLIC; its new id differs on every call
        mutates=True,
    ),
    *(
        Probe(
            endpoint=("POST", "/api/film"),
            path="/api/film",
            body=json.dumps(
                {
                    "names": [{"text": f"Synthetic new film {CANARY}", "language": "vi"}],
                    "format": "movie",
                    "style": "other",
                    **sensitivity,
                }
            ),
            returns_data=True,  # refused in PUBLIC mode; created with canary in PRIVATE mode
            mutates=True,
        )
        for sensitivity in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
    ),
    Probe(
        endpoint=("GET", "/api/film/{entry_id}/episodes"),
        path=f"/api/film/{ID}/episodes",
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/film/{entry_id}/episodes"),
        path=f"/api/film/{ID}/episodes",
        body='{"season": 2, "first": 1, "last": 2}',
        returns_data=False,  # new empty episodes; their new ids differ on every call
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/film/{entry_id}/episodes/watched-up-to"),
        path=f"/api/film/{ID}/episodes/watched-up-to",
        body='{"season": 1, "number": 2}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/episodes/{episode_id}"),
        path=f"/api/episodes/{ID}",
        body='{"watched": true}',
        returns_data=True,  # the episode, with its title
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/episodes/{episode_id}"),
        path=f"/api/episodes/{ID}",
        returns_data=False,  # a bare 204 or 404
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "' + NAME + '", "module": "film"}',
        returns_data=True,
    ),
    # Every film matches these (by director, cast and review, with the shared tag).
    *(
        Probe(
            endpoint=("POST", "/api/search/module"),
            path="/api/search/module",
            body=body,
            returns_data=True,
        )
        for body in (
            '{"text": "synthetic film alias", "module": "film"}',
            '{"text": "synthetic film review", "module": "film"}',
            '{"text": "synthetic film review", "module": "film", "tags": ["'
            + SHARED_TAG_ID
            + '"]}',
        )
    ),
    # Export: the module list, and every module's file. The default file is PUBLIC
    # only in both modes (no positive control), so it is checked by the differential;
    # with `include_private` PRIVATE mode shows the canary and PUBLIC mode is refused.
    Probe(
        endpoint=("GET", "/api/export"),
        path="/api/export",
        returns_data=False,  # module names only, the same in both modes
        differential=True,
    ),
    *(
        Probe(
            endpoint=("GET", "/api/export/{module}"),
            path=f"/api/export/{module}",
            returns_data=False,
            differential=True,
            differential_masks=(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}",),  # this request's time
        )
        for module in (*EXPORT_MODULES, "nothing")
    ),
    *(
        Probe(
            endpoint=("GET", "/api/export/{module}"),
            path=f"/api/export/{module}?include_private=true",
            returns_data=True,
        )
        for module in EXPORT_MODULES
    ),
    # People: lists (each filter, every id as a tag), detail, writes, relationships.
    *(
        Probe(endpoint=("GET", "/api/people"), path=f"/api/people{query}", returns_data=True)
        for query in (
            "",
            "?role=acquaintance",
            "?role=me",
            "?role=creator",
            f"?country={JAPAN_ID}",
            f"?tags={ID}",
        )
    ),
    Probe(endpoint=("GET", "/api/people/{entry_id}"), path=f"/api/people/{ID}", returns_data=True),
    Probe(
        endpoint=("PATCH", "/api/people/{entry_id}"),
        path=f"/api/people/{ID}",
        body='{"note": "synthetic"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/people/{entry_id}"),
        path=f"/api/people/{ID}",
        body='{"role": "me"}',  # would make a PUBLIC person PRIVATE, or meet "Chính tôi"
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/people"),
        path="/api/people",
        body='{"names": [{"text": "synthetic new person", "language": "vi"}], "role": "creator"}',
        returns_data=False,  # the new person is PUBLIC; its new id differs on every call
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/people"),
        path="/api/people",
        body='{"names": [{"text": "synthetic", "language": "vi"}], "role": "me"}',
        returns_data=False,  # refused in PUBLIC mode before "Chính tôi" is looked for
        mutates=True,
        differential=True,
    ),
    *(
        Probe(
            endpoint=("POST", "/api/people"),
            path="/api/people",
            body=json.dumps(
                {
                    "names": [{"text": f"Synthetic new person {CANARY}", "language": "vi"}],
                    "role": "creator",
                    **sensitivity,
                }
            ),
            returns_data=True,
            mutates=True,
        )
        for sensitivity in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
    ),
    *(
        Probe(
            endpoint=("GET", "/api/people/{entry_id}/relationships"),
            path=f"/api/people/{ID}/relationships{query}",
            returns_data=True,
        )
        for query in ("", "?in_contact=false")
    ),
    Probe(
        endpoint=("POST", "/api/people/{entry_id}/relationships"),
        path=f"/api/people/{PUBLIC_PERSON}/relationships",
        body='{"other": "' + ID + '", "kind": "colleague"}',  # every id as the other end
        returns_data=False,  # a new link to a PUBLIC person, or 404 like a missing id
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/people/{entry_id}/relationships"),
        path=f"/api/people/{ID}/relationships",
        body='{"other": "' + PUBLIC_PERSON + '", "kind": "colleague"}',
        returns_data=False,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/relationships/{relationship_id}"),
        path=f"/api/relationships/{ID}",
        body='{"in_contact": true}',
        returns_data=True,  # both people's names
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/relationships/{relationship_id}"),
        path=f"/api/relationships/{ID}",
        returns_data=False,  # a bare 204 or 404
        mutates=True,
        differential=True,
    ),
    # Credits and "Chuyển thể từ": both ends of every credit, writes on every id, the
    # person, adapted and source filters, the source sent back as PUBLIC mode shows it.
    Probe(
        endpoint=("GET", "/api/works/{work_id}/credits"),
        path=f"/api/works/{ID}/credits",
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/works/{work_id}/credits"),
        path=f"/api/works/{ID}/credits",
        body='{"person": "' + PUBLIC_PERSON + '", "role": "other"}',
        returns_data=False,  # a new credit on a visible work, or 404 like a missing id
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/works/{work_id}/credits"),
        path=f"/api/works/{PUBLIC_WORK}/credits",
        body='{"person": "' + ID + '", "role": "other"}',  # every person as the other end
        returns_data=False,
        mutates=True,
        targets=(Person,),
    ),
    Probe(
        endpoint=("PATCH", "/api/credits/{credit_id}"),
        path=f"/api/credits/{ID}",
        body='{"position": 9}',
        returns_data=True,  # both ends' names and the character
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/credits/{credit_id}"),
        path=f"/api/credits/{ID}",
        returns_data=False,  # a bare 204 or 404
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("GET", "/api/people/{entry_id}/works"),
        path=f"/api/people/{ID}/works",
        returns_data=True,
    ),
    *(
        Probe(
            endpoint=("GET", f"/api/{module}"),
            path=f"/api/{module}?person={ID}",
            returns_data=True,
            targets=(Person,),
        )
        for module in ("fiction", "film")
    ),
    Probe(
        endpoint=("GET", "/api/film"),
        path=f"/api/film?source={ID}",
        returns_data=True,
        targets=(Fiction,),
    ),
    Probe(
        endpoint=("PATCH", "/api/film/{entry_id}"),
        path=f"/api/film/{ID}",
        body='{"adapted_from": null}',  # what PUBLIC mode shows sent back: a hidden link stays
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/film/{entry_id}"),
        path=f"/api/film/{ID}",
        body='{"adapted_from": "' + PUBLIC_WORK + '"}',
        returns_data=True,  # the same answer whether a hidden source exists
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "' + NAME + '", "module": "people"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic person note", "module": "people"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "people.person"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    # Accounts and platforms: lists (each filter on every id of its kind), detail,
    # writes, the identity clash, a person's accounts.
    *(
        Probe(endpoint=("GET", "/api/accounts"), path=f"/api/accounts{query}", returns_data=True)
        for query in ("", f"?tags={ID}")
    ),
    Probe(
        endpoint=("GET", "/api/accounts"),
        path=f"/api/accounts?platform={ID}",
        returns_data=True,
        targets=(Platform,),
    ),
    Probe(
        endpoint=("GET", "/api/accounts"),
        path=f"/api/accounts?person={ID}",
        returns_data=True,
        targets=(Person,),
    ),
    Probe(
        endpoint=("GET", "/api/accounts/{entry_id}"), path=f"/api/accounts/{ID}", returns_data=True
    ),
    Probe(
        endpoint=("PATCH", "/api/accounts/{entry_id}"),
        path=f"/api/accounts/{ID}",
        body='{"note": "synthetic"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/accounts/{entry_id}"),
        path=f"/api/accounts/{ID}",
        body='{"person": null}',  # what PUBLIC mode shows sent back: a hidden link stays
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/accounts/{entry_id}"),
        path=f"/api/accounts/{ID}",
        body='{"person": "' + PUBLIC_PERSON + '"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/accounts"),
        path="/api/accounts",
        body=json.dumps({**NEW_ACCOUNT, "handle": "synthetic_new"}),
        returns_data=False,  # the new account is PUBLIC; its new id differs on every call
        mutates=True,
    ),
    *(
        Probe(
            endpoint=("POST", "/api/accounts"),
            path="/api/accounts",
            body=json.dumps(
                {
                    "names": [{"text": f"Synthetic new account {CANARY}", "language": "vi"}],
                    "platform": TIKTOK_ID,
                    "handle": "synthetic_private",
                    **sensitivity,
                }
            ),
            returns_data=True,
            mutates=True,
        )
        for sensitivity in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
    ),
    Probe(
        endpoint=("POST", "/api/accounts"),
        path="/api/accounts",
        body=json.dumps({**NEW_ACCOUNT, "external_id": PRIVATE_EXTERNAL_ID}),
        returns_data=False,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/accounts"),
        path="/api/accounts",
        body=json.dumps({**NEW_ACCOUNT, "external_id": TRASHED_EXTERNAL_ID}),  # in the trash
        # The clash with a hidden account answers only the fixed text (scanned for the
        # canary); not in the differential by design: without the hidden account the
        # same request creates one, as dedup's private flags differ by design.
        returns_data=False,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/accounts"),
        path="/api/accounts",
        body='{"names": [{"text": "synthetic", "language": "vi"}], "platform": "'
        + ID
        + '", "handle": "x"}',
        returns_data=False,  # every id as the platform: a hidden one is not found
        mutates=True,
        targets=(Platform,),
    ),
    # Follow decisions: the current-decision filter, the history, writes. Cá nhân
    # accounts end on "unfollowed" (shown in PRIVATE mode: the positive control), Công
    # khai ones on "followed"; the others must not change with PRIVATE rows.
    Probe(
        endpoint=("GET", "/api/accounts"), path="/api/accounts?status=unfollowed", returns_data=True
    ),
    *(
        Probe(
            endpoint=("GET", "/api/accounts"),
            path=f"/api/accounts?status={status}",
            returns_data=False,
            differential=True,
        )
        for status in ("followed", "considering")
    ),
    Probe(
        endpoint=("GET", "/api/accounts/{entry_id}/decisions"),
        path=f"/api/accounts/{ID}/decisions",
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/accounts/{entry_id}/decisions"),
        path=f"/api/accounts/{ID}/decisions",
        body='{"status": "unfollowed", "reason": "synthetic"}',
        returns_data=False,  # a new decision on a visible account, or 404 like a missing id
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/decisions/{decision_id}"),
        path=f"/api/decisions/{ID}",
        body='{"status": "followed"}',
        returns_data=True,  # the decision, with its reason and place
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/decisions/{decision_id}"),
        path=f"/api/decisions/{ID}",
        returns_data=False,  # a bare 204 or 404
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/accounts"),
        path="/api/accounts",
        body=json.dumps(
            {**NEW_ACCOUNT, "handle": "synthetic_decided", "decision": {"status": "followed"}}
        ),
        returns_data=False,  # a new PUBLIC account with its first decision
        mutates=True,
    ),
    # Quick check: every PRIVATE name, and the PRIVATE handle, link and id pasted. In
    # PUBLIC mode a hidden match is only the fixed flags, which (with the prefill they
    # leave out) differ by design, as for dedup.
    *(
        Probe(
            endpoint=("POST", "/api/accounts/check"),
            path="/api/accounts/check",
            body=body,
            returns_data=True,
            differential_ignore=CHECK_BY_DESIGN,
            echoes_input=True,
        )
        for body in (
            '{"text": "' + NAME + '"}',
            json.dumps({"text": f"@{PRIVATE_HANDLE}"}),
            json.dumps({"text": PRIVATE_LINK}),
            json.dumps({"text": f"https://www.facebook.com/profile.php?id={PRIVATE_FACEBOOK_ID}"}),
            json.dumps({"text": PRIVATE_EXTERNAL_ID}),
            json.dumps({"text": TRASHED_EXTERNAL_ID}),  # a hidden account in the trash
            json.dumps({"text": f"@{PRIVATE_HANDLE}", "platform": TIKTOK_ID}),  # on a platform
        )
    ),
    Probe(
        endpoint=("POST", "/api/accounts/check"),
        path="/api/accounts/check",
        body='{"text": "synthetic_handle", "platform": "' + ID + '"}',
        returns_data=False,  # every id as the platform: a hidden one is not found
        differential=True,
        echoes_input=True,
        targets=(Platform,),
    ),
    Probe(
        endpoint=("GET", "/api/people/{entry_id}/accounts"),
        path=f"/api/people/{ID}/accounts",
        returns_data=True,
    ),
    Probe(endpoint=("GET", "/api/platforms"), path="/api/platforms", returns_data=True),
    Probe(
        endpoint=("POST", "/api/platforms"),
        path="/api/platforms",
        body='{"name": "synthetic platform"}',
        returns_data=False,  # PRIVATE mode only: refused the same way in PUBLIC mode
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/platforms/{platform_id}"),
        path=f"/api/platforms/{ID}",
        body='{"name": "synthetic"}',
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic account note", "module": "people"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "people.account"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    # Finance is PRIVATE-only, including writes with real and missing ids.
    *(
        Probe(
            endpoint=("GET", "/api/ledger/report"),
            path=f"/api/ledger/report{query}",
            returns_data=returns_data,
            differential=True,
        )
        for query, returns_data in (
            ("", True),
            (f"?month={timezone.localdate():%Y-%m}", True),
            # The canary ledger's entries are all in the current month.
            (f"?month={timezone.localdate().replace(day=1) - timedelta(days=1):%Y-%m}", False),
            ("?month=2026-13", False),
        )
    ),
    *(
        Probe(
            endpoint=("GET", "/api/ledger"),
            path=f"/api/ledger{query}",
            returns_data=True,
            targets=targets,
        )
        for query, targets in (
            ("", ()),
            (f"?wallet={ID}", (Wallet,)),
            ("?flow=expense", ()),
            ("?flow=income", ()),
            ("?flow=transfer", ()),
            (f"?category={ID}", (Category,)),
            ("?from=2000-01-01", ()),
            ("?to=2100-12-31", ()),
            ("?limit=1&offset=1", ()),
        )
    ),
    Probe(
        endpoint=("POST", "/api/ledger"),
        path="/api/ledger",
        body=json.dumps(
            {
                "flow": "expense",
                "wallet": ID,
                "category": "01a26cdb-d37f-7551-a269-f33a2b7be60b",
                "amount": "45000",
                "note": f"Synthetic new expense {CANARY}",
            }
        ),  # The seeded "Ăn uống" category (finance 0002).
        returns_data=True,
        mutates=True,
        targets=(Wallet,),
    ),
    Probe(
        endpoint=("POST", "/api/ledger"),
        path="/api/ledger",
        body=json.dumps(
            {
                "flow": "transfer",
                "wallet": PRIVATE_WALLET,
                "to_wallet": ID,
                "amount": "100",
                "to_amount": "100",
                "note": f"Synthetic new transfer {CANARY}",
            }
        ),
        returns_data=True,
        mutates=True,
        targets=(Wallet,),
    ),
    Probe(
        endpoint=("POST", "/api/ledger"),
        path="/api/ledger",
        body=json.dumps(
            {
                "flow": "expense",
                "wallet": PRIVATE_WALLET,
                "category": ID,
                "amount": "45000",
                "note": f"Synthetic expense with a private category {CANARY}",
            }
        ),
        returns_data=True,
        mutates=True,
        targets=(Category,),
    ),
    Probe(endpoint=("GET", "/api/ledger/{entry_id}"), path=f"/api/ledger/{ID}", returns_data=True),
    Probe(
        endpoint=("PATCH", "/api/ledger/{entry_id}"),
        path=f"/api/ledger/{ID}",
        body=json.dumps({"note": f"Synthetic edited expense {CANARY}"}),
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/ledger/{entry_id}"),
        path=f"/api/ledger/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    *(
        Probe(endpoint=("GET", "/api/wallets"), path=f"/api/wallets{query}", returns_data=True)
        for query in (
            "",
            "?type=cash",
            f"?currency={VND_ID}",
            "?closed=true",
            f"?tags={ID}",
        )
    ),
    Probe(
        endpoint=("GET", "/api/wallets/{entry_id}"), path=f"/api/wallets/{ID}", returns_data=True
    ),
    Probe(
        endpoint=("POST", "/api/wallets"),
        path="/api/wallets",
        body=json.dumps(
            {
                "names": [{"text": f"Synthetic new wallet {CANARY}", "language": "en"}],
                "wallet_type": "cash",
                "currency": VND_ID,
                "opening_balance": "10",
            }
        ),
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/wallets/{entry_id}"),
        path=f"/api/wallets/{ID}",
        body='{"closed": true}',
        returns_data=True,
        mutates=True,
    ),
    *(
        Probe(
            endpoint=("GET", "/api/categories"), path=f"/api/categories{query}", returns_data=True
        )
        for query in ("", "?flow=expense", "?flow=income")
    ),
    Probe(
        endpoint=("POST", "/api/categories"),
        path="/api/categories",
        body=json.dumps(
            {"name": f"Synthetic new category {CANARY}", "flow": "expense", "parent": ID}
        ),
        returns_data=True,
        mutates=True,
        targets=(Category,),
    ),
    Probe(
        endpoint=("PATCH", "/api/categories/{category_id}"),
        path=f"/api/categories/{ID}",
        body='{"parent": null}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/categories/{category_id}"),
        path=f"/api/categories/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic wallet reserve", "module": "finance"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "finance.wallet"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    *(
        Probe(endpoint=("GET", "/api/notes"), path=f"/api/notes{query}", returns_data=True)
        for query in ("", "?favorite=true", f"?tags={ID}", f"?tags={SHARED_TAG_ID}&tags={ID}")
    ),
    *(
        Probe(
            endpoint=("POST", "/api/notes"),
            path="/api/notes",
            body=json.dumps(
                {
                    "names": [{"text": f"Synthetic new note {CANARY}", "language": "en"}],
                    "body": f"synthetic new body {CANARY}",
                    **sensitivity,
                }
            ),
            returns_data=True,
            mutates=True,
        )
        for sensitivity in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
    ),
    Probe(endpoint=("GET", "/api/notes/{entry_id}"), path=f"/api/notes/{ID}", returns_data=True),
    Probe(
        endpoint=("PATCH", "/api/notes/{entry_id}"),
        path=f"/api/notes/{ID}",
        body='{"body": "synthetic changed body"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic kitchen guide", "module": "knowledge"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "knowledge.note"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    *(
        Probe(
            endpoint=("GET", "/api/collections"), path=f"/api/collections{query}", returns_data=True
        )
        for query in ("", "?favorite=true", f"?tags={ID}", f"?tags={SHARED_TAG_ID}&tags={ID}")
    ),
    *(
        Probe(
            endpoint=("POST", "/api/collections"),
            path="/api/collections",
            body=json.dumps(
                {
                    "names": [{"text": f"Synthetic new collection {CANARY}", "language": "en"}],
                    "description": f"synthetic new description {CANARY}",
                    **sensitivity,
                }
            ),
            returns_data=True,
            mutates=True,
        )
        for sensitivity in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
    ),
    Probe(
        endpoint=("GET", "/api/collections/{entry_id}"),
        path=f"/api/collections/{ID}",
        returns_data=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/collections/{entry_id}"),
        path=f"/api/collections/{ID}",
        body='{"description": "synthetic changed description"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("GET", "/api/collections/{entry_id}/items"),
        path=f"/api/collections/{ID}/items",
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/collections/{entry_id}/items"),
        path=f"/api/collections/{ID}/items",
        body=json.dumps({"entry": PUBLIC_WORK, "position": 32_767}),
        returns_data=False,  # the response describes the fixed PUBLIC entry, not the parent
        differential=True,
        differential_ignore=("id",),  # the new link gets a fresh UUID on each request
        mutates=True,
    ),
    *(
        Probe(
            endpoint=("POST", "/api/collections/{entry_id}/items"),
            path=f"/api/collections/{PUBLIC_COLLECTION}/items",
            body=json.dumps({"entry": ID, **order}),
            targets=(Entry,),
            returns_data=True,
            differential_ignore=("id",),  # the new link gets a fresh UUID on each request
            mutates=True,
        )
        # 3 appends after the two PUBLIC items, even though PRIVATE sees a third.
        for order in ({}, {"position": 1}, {"position": 3})
    ),
    *(
        Probe(
            endpoint=("PATCH", "/api/collection-items/{item_id}"),
            path=f"/api/collection-items/{ID}",
            body=body,  # returns the current note when the item is visible
            returns_data=True,
            mutates=True,
        )
        # 2 is the shown rank of the PUBLIC item immediately after the hidden one.
        for body in ("{}", '{"position": 1}', '{"position": 2}')
    ),
    Probe(
        endpoint=("DELETE", "/api/collection-items/{item_id}"),
        path=f"/api/collection-items/{ID}",
        returns_data=False,
        differential=True,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic winter anthology", "module": "collection"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "collection.collection"}',
        returns_data=True,
        differential_ignore=("private_exact", "private_similar", "message"),
    ),
    Probe(
        endpoint=("GET", "/api/canary-test/notes"),
        path="/api/canary-test/notes",
        returns_data=True,
    ),
    Probe(
        endpoint=("GET", "/api/canary-test/notes/{note_id}"),
        path=f"/api/canary-test/notes/{ID}",
        returns_data=True,
    ),
    Probe(
        endpoint=("GET", "/api/canary-test/lines"),
        path="/api/canary-test/lines",
        returns_data=True,
    ),
    Probe(
        endpoint=("GET", "/api/canary-leaky/notes/{note_id}"),
        path=f"/api/canary-leaky/notes/{ID}",
        returns_data=True,
        leaky=True,
    ),
    Probe(
        endpoint=("GET", "/api/canary-leaky/hidden/{note_id}"),
        path=f"/api/canary-leaky/hidden/{ID}",
        returns_data=True,
        leaky=True,
    ),
    Probe(
        endpoint=("POST", "/api/canary-leaky/empty-trash"),
        path="/api/canary-leaky/empty-trash",
        returns_data=False,
        mutates=True,
        leaky=True,
    ),
    Probe(
        endpoint=("POST", "/api/canary-leaky/record-change"),
        path="/api/canary-leaky/record-change",
        returns_data=False,
        mutates=True,
        leaky=True,
    ),
    Probe(
        endpoint=("GET", "/api/canary-leaky/count"),
        path="/api/canary-leaky/count",
        returns_data=False,
        leaky=True,
    ),
    *(
        Probe(endpoint=("GET", "/api/places"), path=f"/api/places{query}", returns_data=True)
        for query in (
            "",
            "?type=food&status=visited",
            f"?province={LAM_DONG_ID}",
            f"?country={JAPAN_ID}",
            f"?tags={SHARED_TAG_ID}",
            f"?tags={ID}",
        )
    ),
    *(
        Probe(
            endpoint=("POST", "/api/places"),
            path="/api/places",
            body=json.dumps(
                {
                    "names": [{"text": f"Synthetic new place {CANARY}", "language": "en"}],
                    "street": f"Synthetic new street {CANARY}",
                    "review": f"Synthetic new review {CANARY}",
                    **flags,
                }
            ),
            returns_data=True,
            mutates=True,
            differential_ignore=("id",),
        )
        for flags in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
    ),
    Probe(endpoint=("GET", "/api/places/{entry_id}"), path=f"/api/places/{ID}", returns_data=True),
    Probe(
        endpoint=("PATCH", "/api/places/{entry_id}"),
        path=f"/api/places/{ID}",
        body='{"status": "want"}',
        returns_data=True,
        mutates=True,
    ),
    *(
        Probe(
            endpoint=("POST", "/api/search/module"),
            path="/api/search/module",
            body=json.dumps({"text": text, "module": "location"}),
            returns_data=True,
        )
        for text in ("synthetic review", "xuân hương")
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "location.place"}',
        returns_data=True,
        differential_ignore=CHECK_BY_DESIGN,
    ),
    *(
        probe
        for path, kind in (
            ("/api/feed/sources", "feed.source"),
            ("/api/feed/articles", "feed.article"),
        )
        for probe in (
            *(
                Probe(endpoint=("GET", path), path=f"{path}{query}", returns_data=True)
                for query in (
                    "",
                    "?favorite=true",
                    f"?tags={ID}",
                    f"?tags={SHARED_TAG_ID}&tags={ID}",
                )
            ),
            *(
                Probe(
                    endpoint=("POST", path),
                    path=path,
                    body=json.dumps(
                        {
                            "names": [
                                {"text": f"Synthetic added {kind} {CANARY}", "language": "en"}
                            ],
                            "url": f"https://added-feed.test/{CANARY}",
                            **flags,
                        }
                    ),
                    returns_data=True,
                    mutates=True,
                    differential_ignore=("id",),
                )
                for flags in ({"nsfw": True}, {"sensitivity_override": "PRIVATE"})
            ),
            Probe(endpoint=("GET", f"{path}/{{entry_id}}"), path=f"{path}/{ID}", returns_data=True),
            Probe(
                endpoint=("PATCH", f"{path}/{{entry_id}}"),
                path=f"{path}/{ID}",
                body='{"url": "https://edited-feed.test/new"}',
                returns_data=True,
                mutates=True,
            ),
            Probe(
                endpoint=("POST", "/api/dedup"),
                path="/api/dedup",
                body=json.dumps({"text": NAME, "kind": kind}),
                returns_data=True,
                differential_ignore=CHECK_BY_DESIGN,
            ),
        )
    ),
    Probe(endpoint=("GET", "/api/feed/items"), path="/api/feed/items", returns_data=True),
    Probe(
        endpoint=("GET", "/api/feed/items"),
        path=f"/api/feed/items?source={ID}",
        returns_data=True,
        targets=(Source,),
    ),
    Probe(
        endpoint=("POST", "/api/feed/items/save"),
        path="/api/feed/items/save",
        body=json.dumps({"item_ids": [ID]}),
        mutates=True,
        targets=(Item,),
        # The UUID is new on each rolled-back save; the message still has the saved count.
        differential=True,
        differential_ignore=("saved",),
        returns_data=False,
    ),
    *(
        Probe(
            endpoint=("POST", "/api/feed/fetch"),
            path="/api/feed/fetch",
            body=json.dumps({"source_ids": ids}),
            mutates=True,
            returns_data=True,
            targets=(Source,),
        )
        for ids in ([], [ID])
    ),
    *(
        Probe(
            endpoint=("POST", "/api/search/module"),
            path="/api/search/module",
            body=json.dumps({"text": text, "module": "feed"}),
            returns_data=True,
        )
        for text in ("synthetic rss", "synthetic feed summary", "canary-private.test")
    ),
    Probe(
        endpoint=("GET", "/api/provinces/{province_id}/wards"),
        path=f"/api/provinces/{LAM_DONG_ID}/wards",
        returns_data=False,
        differential=True,
    ),
    # Reference lists: public standards, no PRIVATE data by design (no positive control).
    *(
        Probe(endpoint=("GET", path), path=path, returns_data=False, differential=True)
        for path in (
            "/api/reference/countries",
            "/api/reference/languages",
            "/api/reference/currencies",
            "/api/provinces",
        )
    ),
    Probe(endpoint=("GET", "/api/health"), path="/api/health", returns_data=False),
    Probe(endpoint=("GET", "/api/auth/me"), path="/api/auth/me", returns_data=False),
    Probe(endpoint=("GET", "/api/auth/csrf"), path="/api/auth/csrf", returns_data=False),
    Probe(endpoint=("GET", "/api/privacy/status"), path="/api/privacy/status", returns_data=False),
    Probe(endpoint=("GET", "/api/openapi.json"), path="/api/openapi.json", returns_data=False),
    Probe(endpoint=("GET", "/api/docs"), path="/api/docs", returns_data=False),
    Probe(endpoint=("GET", "/privacy/unlock/"), path="/privacy/unlock/", returns_data=False),
    Probe(endpoint=("GET", "/privacy/pin/"), path="/privacy/pin/", returns_data=False),
]

# A module's own routes read its own records by id: the full id matrix there, one id
# of every other kind (cross-kind ids must still look missing). Keeps the scan's cost
# growing per module, not per module squared. Exact routes only: a new route gets
# every id until it is listed here, and a listed probe must reach PRIVATE ids of its
# targets (`scan.probe_ids` checks it).
ENTRY_ROUTES = (
    "/api/entries/{entry_id}", "/api/entries/{entry_id}/names", "/api/entries/{entry_id}/tags",
    "/api/entries/{entry_id}/tags/{tag_id}", "/api/entries/{entry_id}/trash",
    "/api/entries/{entry_id}/rating", "/api/entries/{entry_id}/favorite",
    "/api/entries/{entry_id}/sensitivity", "/api/trash/{entry_id}",
    "/api/trash/{entry_id}/restore",
)  # fmt: skip
ROUTE_TARGETS: dict[str, tuple[type[Model], ...]] = {
    **dict.fromkeys(ENTRY_ROUTES, (Entry,)),
    "/api/names/{name_id}": (EntryName,),
    "/api/names/{name_id}/primary": (EntryName,),
    "/api/fiction/{entry_id}": (Fiction,),
    "/api/film/{entry_id}": (Film,),
    "/api/film/{entry_id}/episodes": (Film,),
    "/api/film/{entry_id}/episodes/watched-up-to": (Film,),
    "/api/episodes/{episode_id}": (Episode,),
    "/api/people/{entry_id}": (Person,),
    "/api/people/{entry_id}/relationships": (Person,),  # the other end in the body too
    "/api/relationships/{relationship_id}": (Relationship,),
    "/api/works/{work_id}/credits": (Fiction, Film),
    "/api/credits/{credit_id}": (Credit,),
    "/api/people/{entry_id}/works": (Person,),
    "/api/accounts/{entry_id}": (Account,),
    "/api/accounts/{entry_id}/decisions": (Account,),
    "/api/decisions/{decision_id}": (FollowDecision,),
    "/api/people/{entry_id}/accounts": (Person,),
    "/api/platforms/{platform_id}": (Platform,),
    "/api/wallets/{entry_id}": (Wallet,),
    "/api/ledger/{entry_id}": (LedgerEntry,),
    "/api/categories/{category_id}": (Category,),
    "/api/notes/{entry_id}": (Note,),
    "/api/places/{entry_id}": (Place,),
    "/api/feed/sources/{entry_id}": (Source,),
    "/api/feed/articles/{entry_id}": (Article,),
    "/api/collections/{entry_id}": (Collection,),
    "/api/collections/{entry_id}/items": (Collection,),
    "/api/collection-items/{item_id}": (CollectionItem,),
    "/api/media/{media_id}": (Media,),
    "/api/media/{media_id}/file": (Media,),
    "/api/media/{media_id}/small": (Media,),
}
MODULE_LISTS = (
    "/api/entries",
    "/api/fiction",
    "/api/film",
    "/api/people",
    "/api/accounts",
    "/api/wallets",
    "/api/notes",
    "/api/places",
    "/api/feed/sources",
    "/api/feed/articles",
    "/api/collections",
)


def _targeted(probe: Probe) -> Probe:
    if probe.targets:
        return probe
    route = probe.endpoint[1]
    if probe.endpoint == ("POST", "/api/media") and probe.body and ID in probe.body:
        return replace(probe, targets=(Entry,))
    if probe.path.startswith(f"/api/entries/{PUBLIC_ENTRY}/tags/"):
        return replace(probe, targets=(Tag,))  # every id as the tag of one PUBLIC entry
    if route in ROUTE_TARGETS:
        return replace(probe, targets=ROUTE_TARGETS[route])
    if route in MODULE_LISTS and f"tags={ID}" in probe.path:
        return replace(probe, targets=(Tag,))  # only a tag id can narrow the list
    return probe


PROBES = [_targeted(probe) for probe in PROBES]

# Endpoints the scan does not call, with the reason.
ALLOWLIST_PREFIXES = {
    "/admin/": "PRIVATE-mode tool; the gate that sends PUBLIC mode to the PIN page is "
    "tested in apps/users (test_privacy_http). Its redirect may carry a record UUID.",
}
ALLOWLIST = {
    ("GET", "/api/"): "ninja's API root: not a page",
    ("POST", "/api/auth/login"): "changes the session (login): tested in apps/users",
    ("POST", "/api/auth/logout"): "ends the session: tested in apps/users",
    ("POST", "/api/privacy/unlock"): "changes the mode: tested in apps/users",
    ("POST", "/api/privacy/lock"): "changes the mode: tested in apps/users",
    ("GET", "/privacy/lock/"): "POST-only page that changes the mode: tested in apps/users",
}
