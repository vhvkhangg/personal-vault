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
from pathlib import Path
from typing import Any

from django.db.models import Model

from apps.collection.models import Collection, CollectionItem
from apps.feed.models import Article, Item, Source
from apps.fiction.models import Chapter, Fiction
from apps.film.models import Episode, Film
from apps.finance.models import (
    BankMail,
    Budget,
    Category,
    LedgerEntry,
    Recurring,
    RecurringTurn,
    Wallet,
    WalletCheck,
)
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
)
from apps.portability.exporters import EXPORTERS
from apps.reader.models import Page
from apps.vault.models import Entry, EntryName, Tag, WorkArc
from tests.canary.factory import (
    CANARY,
    NORMAL_MARKER,
    PRIVATE_EXTERNAL_ID,
    PRIVATE_FACEBOOK_ID,
    PRIVATE_HANDLE,
    PRIVATE_LINK,
    PRIVATE_YOUTUBE_VIDEO,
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
PRIVATE_COLLECTION = "{private_collection}"  # one fixed live NSFW collection (path)
PUBLIC_FILLED = "{public_filled}"  # one fixed PUBLIC collection that fills itself (path)
PUBLIC_WALLET = "{public_wallet}"  # one fixed source wallet in a ledger POST
PUBLIC_RECURRING = "{public_recurring}"  # one waiting repeat for turn POST
PUBLIC_REVIEW_STATE = "{public_review_state}"  # row token for PUBLIC_RECURRING today
PUBLIC_REOPEN_STATE = "{public_reopen_state}"  # turn token for PUBLIC_RECURRING 7 days ago
PUBLIC_WAITING_MAIL = "{public_waiting_mail}"  # one waiting bank mail
PUBLIC_WAITING_MAIL_STATE = "{public_waiting_mail_state}"  # row token for PUBLIC_WAITING_MAIL
PUBLIC_SKIPPED_MAIL_STATE = "{public_skipped_mail_state}"  # token for one skipped bank mail
# Expanded when each test runs, never at import time.
TODAY = "{today}"
SEVEN_DAYS_AGO = "{seven_days_ago}"
THIS_MONTH = "{this_month}"
LAST_MONTH = "{last_month}"
THIS_YEAR = "{this_year}"
# Records nothing hides: they cannot be marked NSFW, and PUBLIC mode shows them all. A
# route that reads them by id has no PRIVATE id of its own to send.
NEVER_HIDDEN: frozenset[type[Model]] = frozenset(
    {
        Platform,
        Wallet,
        WalletCheck,
        Budget,
        LedgerEntry,
        Category,
        Recurring,
        RecurringTurn,
        BankMail,
        Note,
        Place,
        Source,
        Item,
        Article,
        Page,
    }
)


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
    headers: tuple[tuple[str, str], ...] = ()  # extra HTTP request headers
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
    # This probe changes that link (model, field): by design a normal record whose link is an
    # NSFW entry answers with the fixed refusal (`vault.LinkedToNsfw`), and only such a one.
    changes_link: tuple[type[Entry], str] | None = None
    # Models this probe reads by id. Their ids are all sent; of every other model one
    # PRIVATE id (`scan.sample_ids`) and the unknown id. Empty: every id (the default).
    targets: tuple[type[Model], ...] = ()
    # The answer repeats the body's "text" in its `prefill` (the quick check): those
    # prefill values read from the paste are blanked before scanning, nothing else.
    echoes_input: bool = False
    # Reader and the assistant never show NSFW, with the PIN too: text of a normal record
    # their answer must hold in both modes, as the positive control instead of the canary.
    marker: str = ""


def shown(**values: Any) -> Probe:
    """A probe of records nothing hides: PRIVATE mode has no canary to show (no positive
    control), and the answer must not change with the PRIVATE rows of other modules."""
    return Probe(returns_data=False, differential=True, **values)


# Keys of dedup and of the quick check that differ by design with hidden matches
# (privacy.md → Dedup).
DEDUP_BY_DESIGN = ("nsfw_exact", "nsfw_similar", "message")
CHECK_BY_DESIGN = (*DEDUP_BY_DESIGN, "prefill")
TIKTOK_ID = "01a21afd-4d77-7357-b526-cc329088ca3b"  # seeded (fixed id, people 0003)
NEW_ACCOUNT = {"names": [{"text": "synthetic", "language": "vi"}], "platform": TIKTOK_ID}

EXPORT_MODULES = tuple(exporter.module for exporter in EXPORTERS.all())
NSFW_EXPORT_MODULES = {"fiction", "film", "people", "accounts", "collections"}

# Takes the mode from the session: only the `open` state can catch it.
LEAKY_SESSION_NOTES = Probe(
    endpoint=("GET", "/api/canary-leaky/session-notes"),
    path="/api/canary-leaky/session-notes",
    returns_data=True,
    leaky=True,
)

# The same bytes as a hidden entry's picture, added to a PUBLIC entry: a normal upload that
# says nothing about the other one. Its new id differs on every call, so test_canary.py
# compares the answers with and without PRIVATE rows.
PRIVATE_IMAGE_DUPLICATE = Probe(
    endpoint=("POST", "/api/media"),
    path="/api/media",
    body=json.dumps({"entry": PUBLIC_ENTRY}),
    multipart_files=(("files", "probe.png", private_picture()),),
    returns_data=False,
    mutates=True,
)

ASSISTANT_SEARCH = ("POST", "/api/assistant/search")
ASSISTANT_MEANING = shown(
    endpoint=ASSISTANT_SEARCH,
    path=ASSISTANT_SEARCH[1],
    body=json.dumps({"text": "quartz"}),
    marker="Slate",
)
ASSISTANT_ENTRY_WORDS = [
    shown(
        endpoint=ASSISTANT_SEARCH,
        path=ASSISTANT_SEARCH[1],
        body=json.dumps({"text": f"{word} {NORMAL_MARKER}", "scope": kind}),
        marker=NORMAL_MARKER,
    )
    for kind in ("fiction.fiction", "film.film")
    for word in ("reticentname", "Beside", "reticentreview")
]

ANSWER_PATH = "/api/assistant/answers"
ANSWER_ID = "{answer_id}"
# IDs and wall-clock times vary on each ask. Sources, text and status still compare.
_ANSWER_VOLATILE = ("id", "elapsed_seconds")
_ANSWER_TIME = (r"Xong sau [0-9]+ giây",)
# Words of the hidden entries, and one of the normal ones so that the answer has sources.
ASSISTANT_QUESTION = f"{CANARY} {NORMAL_MARKER}"
ASSISTANT_ANSWER = shown(
    endpoint=("POST", ANSWER_PATH),
    path=ANSWER_PATH,
    body=json.dumps({"question": ASSISTANT_QUESTION}),
    marker=NORMAL_MARKER,
    mutates=True,
    differential_ignore=_ANSWER_VOLATILE,
    differential_masks=_ANSWER_TIME,
)
ASSISTANT_MUST_HAVE = shown(
    endpoint=("POST", ANSWER_PATH),
    path=ANSWER_PATH,
    body=json.dumps({"question": NORMAL_MARKER, "must_have": [CANARY]}),
    marker="trong giới hạn đã đặt",
    mutates=True,
    differential_ignore=_ANSWER_VOLATILE,
    differential_masks=_ANSWER_TIME,
)
ASSISTANT_MUST_NOT_HAVE = shown(
    endpoint=("POST", ANSWER_PATH),
    path=ANSWER_PATH,
    body=json.dumps({"question": NORMAL_MARKER, "must_not_have": [CANARY]}),
    marker="Nguồn:",
    mutates=True,
    differential_ignore=_ANSWER_VOLATILE,
    differential_masks=_ANSWER_TIME,
)
ASSISTANT_PAGE_ANSWER = shown(
    endpoint=("POST", ANSWER_PATH),
    path=ANSWER_PATH,
    body=json.dumps({"question": "quartz", "page_id": ID}),
    marker="Reader sample",
    mutates=True,
    targets=(Page,),
    differential_ignore=_ANSWER_VOLATILE,
    differential_masks=_ANSWER_TIME,
)
# The scan asks `NORMAL_MARKER` before it reads the list.
ASSISTANT_ANSWER_LIST = shown(
    endpoint=("GET", ANSWER_PATH),
    path=ANSWER_PATH,
    marker=NORMAL_MARKER,
    differential_masks=(r'"(id|created)": "[^"]+"',),  # new on every ask
)
ASSISTANT_ANSWER_ACTIONS = (
    shown(
        endpoint=("GET", f"{ANSWER_PATH}/{{id}}"),
        path=f"{ANSWER_PATH}/{ANSWER_ID}",
        marker=NORMAL_MARKER,
        differential_ignore=_ANSWER_VOLATILE,
        differential_masks=_ANSWER_TIME,
    ),
    shown(
        endpoint=("POST", f"{ANSWER_PATH}/{{id}}/stop"),
        path=f"{ANSWER_PATH}/{ANSWER_ID}/stop",
        marker=NORMAL_MARKER,
        mutates=True,
        differential_ignore=_ANSWER_VOLATILE,
        differential_masks=_ANSWER_TIME,
    ),
)
ASSISTANT_ANSWER_PROBES = (
    ASSISTANT_ANSWER,
    ASSISTANT_MUST_HAVE,
    ASSISTANT_MUST_NOT_HAVE,
    ASSISTANT_PAGE_ANSWER,
    ASSISTANT_ANSWER_LIST,
    *ASSISTANT_ANSWER_ACTIONS,
)

BANK_MAIL_READ = shown(
    endpoint=("POST", "/api/bank-mail/read"),
    path="/api/bank-mail/read",
    mutates=True,
)

PROBES = [
    shown(
        endpoint=ASSISTANT_SEARCH,
        path=ASSISTANT_SEARCH[1],
        body=json.dumps({"text": f"{CANARY} {NORMAL_MARKER}"}),
        marker=NORMAL_MARKER,
    ),
    shown(
        endpoint=ASSISTANT_SEARCH,
        path=ASSISTANT_SEARCH[1],
        body=json.dumps({"text": f"{NAME} {NORMAL_MARKER}"}),
        marker=NORMAL_MARKER,
    ),
    ASSISTANT_MEANING,
    *ASSISTANT_ENTRY_WORDS,
    shown(
        endpoint=ASSISTANT_SEARCH,
        path=ASSISTANT_SEARCH[1],
        body=json.dumps({"text": "synthetic review", "scope": "location.place"}),
        marker="Synthetic review",
    ),
    *ASSISTANT_ANSWER_PROBES,
    shown(
        endpoint=("GET", "/api/assistant/pages/{page_id}/lookup"),
        path=f"/api/assistant/pages/{ID}/lookup",
        marker="Reader sample",
        targets=(Page,),
    ),
    shown(endpoint=("GET", "/api/reader/tree"), path="/api/reader/tree", marker="Reader sample"),
    shown(
        endpoint=("GET", "/api/reader/pages/{page_id}"),
        path=f"/api/reader/pages/{ID}",
        marker="Visible sample",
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
        body='{"is_primary": false, "caption": "Chú thích thử"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/media/{media_id}"),
        path=f"/api/media/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(endpoint=("GET", "/api/media/trash"), path="/api/media/trash", returns_data=True),
    Probe(
        endpoint=("GET", "/api/media/check"),
        path="/api/media/check",
        returns_data=True,
        # It counts the pictures of a normal entry in the trash too, which every other address
        # hides, so the fixtures delete them with the hidden ones. The number itself:
        # test_canary.py → test_the_picture_check_counts_only_normal_pictures.
        differential_masks=(r'"pictures": ?\d+',),
    ),
    Probe(
        endpoint=("POST", "/api/media/check"),
        path="/api/media/check",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/media/repair"),
        path="/api/media/repair",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/media/trash/{media_id}/restore"),
        path=f"/api/media/trash/{ID}/restore",
        returns_data=True,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/media/trash/{media_id}"),
        path=f"/api/media/trash/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    *(
        Probe(
            endpoint=("GET", f"/api/media/{{media_id}}/{kind}"),
            path=f"/api/media/{ID}/{kind}",
            headers=headers,
            returns_data=True,
        )
        for kind in ("file", "small")
        for headers in ((), (("Sec-Fetch-Dest", "document"),))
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
    # Dedup: by design (brief §4.3) PUBLIC mode may say that *some* NSFW entry has the name
    # (nsfw_exact / nsfw_similar / message); the match lists must not change.
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "all_kinds": true}',
        returns_data=True,
        differential_ignore=DEDUP_BY_DESIGN,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "canarytest.canarynote"}',
        returns_data=True,
        differential_ignore=DEDUP_BY_DESIGN,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "film.film"}',
        returns_data=True,
        differential_ignore=DEDUP_BY_DESIGN,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "fiction.fiction"}',
        returns_data=True,
        differential_ignore=DEDUP_BY_DESIGN,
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
        endpoint=("GET", "/api/entries/{entry_id}/arcs"),
        path=f"/api/entries/{ID}/arcs",
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/entries/{entry_id}/arcs"),
        path=f"/api/entries/{ID}/arcs",
        body='{"name": "synthetic new arc"}',
        returns_data=False,  # new stage; its new id differs on every call
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/arcs/{arc_id}"),
        path=f"/api/arcs/{ID}",
        body='{"summary": "synthetic"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/arcs/{arc_id}"),
        path=f"/api/arcs/{ID}",
        body="{}",
        returns_data=True,  # changes nothing and answers the stage with its stored text
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/arcs/{arc_id}"),
        path=f"/api/arcs/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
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
    *(
        Probe(
            endpoint=("PUT", "/api/entries/{entry_id}/nsfw"),
            path=f"/api/entries/{ID}/nsfw",
            body=body,  # false would SHOW a PRIVATE entry if PUBLIC mode reached it
            returns_data=False,  # a bare 204, 404, or the fixed text that asks for the PIN
            mutates=True,
            differential=True,
        )
        for body in ('{"nsfw": false}', '{"nsfw": true}')
    ),
    Probe(
        endpoint=("PUT", "/api/entries/{entry_id}/rating"),
        path=f"/api/entries/{ID}/rating",
        body='{"rating": 1}',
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
        body='{"progress": {"kind": "chapter", "number": 3}}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/fiction/{entry_id}/next-chapter"),
        path=f"/api/fiction/{ID}/next-chapter",
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("GET", "/api/fiction/{entry_id}/chapters"),
        path=f"/api/fiction/{ID}/chapters",
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/fiction/{entry_id}/chapters"),
        path=f"/api/fiction/{ID}/chapters",
        body='{"number": 9, "title": "synthetic"}',
        returns_data=False,  # new chapter id differs on every call
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/chapters/{chapter_id}"),
        path=f"/api/chapters/{ID}",
        body='{"title": "synthetic"}',
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/chapters/{chapter_id}"),
        path=f"/api/chapters/{ID}",
        body="{}",
        returns_data=True,  # changes nothing and answers the chapter with its stored text
        mutates=True,
    ),
    Probe(
        endpoint=("DELETE", "/api/chapters/{chapter_id}"),
        path=f"/api/chapters/{ID}",
        returns_data=False,
        mutates=True,
        differential=True,
    ),
    Probe(
        endpoint=("POST", "/api/fiction"),
        path="/api/fiction",
        body='{"names": [{"text": "synthetic new story", "language": "vi"}], "format": "text"}',
        returns_data=False,  # the new story is PUBLIC; its new id differs on every call
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "' + NAME + '", "module": "fiction"}',
        returns_data=True,
    ),
    # Every story matches these (by review and chapter text, with the shared tag).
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
            '{"text": "synthetic chapter title", "module": "fiction"}',
            '{"text": "synthetic chapter note", "module": "fiction"}',
            '{"text": "synthetic chapter summary", "module": "fiction"}',
            '{"text": "synthetic story summary", "module": "fiction"}',
            '{"text": "synthetic story ideas", "module": "fiction"}',
            '{"text": "synthetic story arc", "module": "fiction"}',
            '{"text": "synthetic story arc summary", "module": "fiction"}',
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
        body='{"review": "synthetic"}',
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
        endpoint=("PATCH", "/api/episodes/{episode_id}"),
        path=f"/api/episodes/{ID}",
        body='{"title": "synthetic"}',
        returns_data=True,  # the episode, with its id
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/episodes/{episode_id}"),
        path=f"/api/episodes/{ID}",
        body="{}",
        returns_data=True,  # changes nothing and answers the episode with its stored title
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
            '{"text": "synthetic episode", "module": "film"}',
            '{"text": "synthetic episode note", "module": "film"}',
            '{"text": "synthetic episode summary", "module": "film"}',
            '{"text": "synthetic film summary", "module": "film"}',
            '{"text": "synthetic film ideas", "module": "film"}',
            '{"text": "synthetic film arc", "module": "film"}',
            '{"text": "synthetic film arc summary", "module": "film"}',
        )
    ),
    # Export: the module list, and every module's file. The normal file is PUBLIC only, with
    # the PIN too. The NSFW section has a file of the kinds that can be NSFW: those show the
    # canary there.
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
            returns_data=module in NSFW_EXPORT_MODULES,
            differential=True,
            differential_masks=(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}",),  # this request's time
        )
        for module in (*EXPORT_MODULES, "nothing")
    ),
    # People: lists (each filter, every id as a tag), detail, writes.
    *(
        Probe(endpoint=("GET", "/api/people"), path=f"/api/people{query}", returns_data=True)
        for query in (
            "",
            "?role=acquaintance",
            "?role=me",
            "?role=creator",
            "?relationship=friend",
            "?relationship=stranger",
            "?relationship=family",
            "?lost_contact=true",
            "?lost_contact=false",
            "?relationship=friend&lost_contact=true",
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
        body='{"role": "acquaintance"}',  # no role hides a person
        returns_data=True,
        mutates=True,
    ),
    Probe(
        endpoint=("PATCH", "/api/people/{entry_id}"),
        path=f"/api/people/{ID}",
        body=(
            '{"relationships": ["friend"], "relationship_note": "synthetic", "lost_contact": true}'
        ),
        returns_data=True,
        mutates=True,
    ),
    # "Chính tôi" exists once and is hidden here: PUBLIC mode answers only the fixed text
    # that an NSFW entry is in the way. Not in the differential by design: without the
    # hidden one the same request works, as dedup's flags differ by design.
    Probe(
        endpoint=("PATCH", "/api/people/{entry_id}"),
        path=f"/api/people/{ID}",
        body=(
            '{"role": "me", "relationships": [], "relationship_note": "", "lost_contact": false}'
        ),
        returns_data=False,
        mutates=True,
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
        body=(
            '{"names": [{"text": "synthetic new friend", "language": "vi"}], '
            '"role": "acquaintance", "relationships": ["friend", "colleague"], '
            '"relationship_note": "synthetic", "lost_contact": true}'
        ),
        returns_data=False,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/people"),
        path="/api/people",
        body='{"names": [{"text": "synthetic", "language": "vi"}], "role": "me"}',
        returns_data=False,  # the same fixed text
        mutates=True,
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
        returns_data=True,
        mutates=True,
        changes_link=(Film, "adapted_from"),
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
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body='{"text": "synthetic relationship note", "module": "people"}',
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body='{"text": "' + NAME + '", "kind": "people.person"}',
        returns_data=True,
        differential_ignore=DEDUP_BY_DESIGN,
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
        changes_link=(Account, "holder"),
    ),
    Probe(
        endpoint=("POST", "/api/accounts"),
        path="/api/accounts",
        body=json.dumps({**NEW_ACCOUNT, "handle": "synthetic_new"}),
        returns_data=False,  # the new account is PUBLIC; its new id differs on every call
        mutates=True,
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
        # same request creates one, as dedup's flags differ by design.
        returns_data=False,
        mutates=True,
    ),
    Probe(
        endpoint=("POST", "/api/accounts"),
        path="/api/accounts",
        body='{"names": [{"text": "synthetic", "language": "vi"}], "platform": "'
        + ID
        + '", "handle": "x"}',
        returns_data=False,  # every id as the platform: only a platform's works
        mutates=True,
        targets=(Platform,),
    ),
    # Follow decisions: the current-decision filter, the history, writes. PRIVATE
    # accounts end on "unfollowed" (shown in PRIVATE mode: the positive control), PUBLIC
    # ones on "followed"; the others must not change with PRIVATE rows.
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
            json.dumps({"text": f"@{PRIVATE_HANDLE.lower()}"}),
            json.dumps({"text": PRIVATE_LINK}),
            json.dumps({"text": PRIVATE_YOUTUBE_VIDEO}),
            json.dumps({"text": f"https://www.facebook.com/profile.php?id={PRIVATE_FACEBOOK_ID}"}),
            json.dumps({"text": PRIVATE_EXTERNAL_ID}),
            json.dumps({"text": PRIVATE_EXTERNAL_ID.lower()}),
            json.dumps({"text": TRASHED_EXTERNAL_ID}),  # a hidden account in the trash
            json.dumps({"text": f"@{PRIVATE_HANDLE}", "platform": TIKTOK_ID}),  # on a platform
        )
    ),
    Probe(
        endpoint=("POST", "/api/accounts/check"),
        path="/api/accounts/check",
        body='{"text": "https://www.youtube.com/watch?v=AbC123"}',
        returns_data=False,
        differential=True,
        echoes_input=True,
    ),
    Probe(
        endpoint=("POST", "/api/accounts/check"),
        path="/api/accounts/check",
        body='{"text": "synthetic_handle", "platform": "' + ID + '"}',
        returns_data=False,  # every id as the platform: only a platform's works
        differential=True,
        echoes_input=True,
        targets=(Platform,),
    ),
    Probe(
        endpoint=("GET", "/api/people/{entry_id}/accounts"),
        path=f"/api/people/{ID}/accounts",
        returns_data=True,
    ),
    # A platform is never hidden, even one only PRIVATE accounts use.
    shown(endpoint=("GET", "/api/platforms"), path="/api/platforms"),
    shown(
        endpoint=("POST", "/api/platforms"),
        path="/api/platforms",
        body='{"name": "synthetic platform"}',
        mutates=True,
        differential_ignore=("id",),  # new on every call
    ),
    shown(
        endpoint=("PATCH", "/api/platforms/{platform_id}"),
        path=f"/api/platforms/{ID}",
        body='{"name": "synthetic"}',
        mutates=True,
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
        differential_ignore=DEDUP_BY_DESIGN,
    ),
    # Finance works without the PIN, including writes with real and missing ids.
    *(
        shown(endpoint=("GET", "/api/ledger/report"), path=f"/api/ledger/report{query}")
        for query in (
            "",
            "?kind=week",
            f"?kind=week&date={TODAY}",
            "?kind=week&date=bad",
            f"?kind=month&month={THIS_MONTH}",
            f"?kind=month&month={LAST_MONTH}",
            "?kind=month&month=2026-13",
            "?kind=months",
            f"?kind=months&from={LAST_MONTH}&to={THIS_MONTH}",
            "?kind=months&from=2026-01",
            "?kind=year",
            f"?kind=year&year={THIS_YEAR}",
            "?kind=year&year=1899",
            "?kind=invalid",
        )
    ),
    shown(endpoint=("GET", "/api/ledger/duplicates"), path="/api/ledger/duplicates"),
    shown(
        endpoint=("POST", "/api/ledger/not-duplicates"),
        path="/api/ledger/not-duplicates",
        body=json.dumps({"entries": [ID]}),
        mutates=True,
        targets=(LedgerEntry,),
    ),
    *(
        shown(endpoint=("GET", "/api/ledger"), path=f"/api/ledger{query}", targets=targets)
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
    *(
        shown(
            endpoint=("POST", "/api/ledger"),
            path="/api/ledger",
            body=json.dumps(entry),
            mutates=True,
            targets=targets,
            differential_ignore=("id",),  # new on every call
        )
        for entry, targets in (
            (
                {
                    "flow": "expense",
                    "wallet": ID,
                    # The seeded "Ăn uống" category (finance 0002).
                    "category": "01a26cdb-d37f-7551-a269-f33a2b7be60b",
                    "amount": "45000",
                },
                (Wallet,),
            ),
            (
                {
                    "flow": "transfer",
                    "wallet": PUBLIC_WALLET,
                    "to_wallet": ID,
                    "amount": "100",
                    "to_amount": "100",
                },
                (Wallet,),
            ),
            (
                {"flow": "expense", "wallet": PUBLIC_WALLET, "category": ID, "amount": "45000"},
                (Category,),
            ),
        )
    ),
    shown(endpoint=("GET", "/api/ledger/{entry_id}"), path=f"/api/ledger/{ID}"),
    shown(
        endpoint=("PATCH", "/api/ledger/{entry_id}"),
        path=f"/api/ledger/{ID}",
        body='{"note": "synthetic edited expense"}',
        mutates=True,
    ),
    shown(endpoint=("DELETE", "/api/ledger/{entry_id}"), path=f"/api/ledger/{ID}", mutates=True),
    *(
        shown(endpoint=("GET", "/api/wallets"), path=f"/api/wallets{query}")
        for query in (
            "",
            "?type=cash",
            f"?currency={VND_ID}",
            "?closed=true",
            f"?tags={ID}",
        )
    ),
    shown(endpoint=("GET", "/api/wallets/{entry_id}"), path=f"/api/wallets/{ID}"),
    shown(
        endpoint=("POST", "/api/wallets"),
        path="/api/wallets",
        body=json.dumps(
            {
                "names": [{"text": "Synthetic new wallet", "language": "en"}],
                "wallet_type": "cash",
                "currency": VND_ID,
                "opening_balance": "10",
                "mail_tails": "1234, momo",
            }
        ),
        mutates=True,
        # New on every call: the row's id and times, and the ids of its names.
        differential_ignore=("id", "names", "created_at", "updated_at"),
    ),
    shown(
        endpoint=("PATCH", "/api/wallets/{entry_id}"),
        path=f"/api/wallets/{ID}",
        body='{"closed": true, "mail_tails": "9876"}',
        mutates=True,
        differential_ignore=("updated_at",),  # the time of this request, not data
    ),
    shown(
        endpoint=("GET", "/api/wallets/{entry_id}/checks"),
        path=f"/api/wallets/{ID}/checks",
    ),
    shown(
        endpoint=("POST", "/api/wallets/{entry_id}/checks"),
        path=f"/api/wallets/{ID}/checks",
        body='{"balance": "100"}',
        mutates=True,
        differential_ignore=("id",),  # new on every call
    ),
    shown(
        endpoint=("GET", "/api/wallets/{entry_id}/checks/{check_id}"),
        path=f"/api/wallets/{PUBLIC_WALLET}/checks/{ID}",
    ),
    shown(
        endpoint=("DELETE", "/api/wallets/{entry_id}/checks/{check_id}"),
        path=f"/api/wallets/{PUBLIC_WALLET}/checks/{ID}",
        mutates=True,
    ),
    *(
        shown(endpoint=("GET", "/api/categories"), path=f"/api/categories{query}")
        for query in ("", "?flow=expense", "?flow=income")
    ),
    shown(
        endpoint=("POST", "/api/categories"),
        path="/api/categories",
        body=json.dumps({"name": "Synthetic new category", "flow": "expense", "parent": ID}),
        mutates=True,
        targets=(Category,),
        differential_ignore=("id",),  # new on every call
    ),
    shown(
        endpoint=("PATCH", "/api/categories/{category_id}"),
        path=f"/api/categories/{ID}",
        body='{"parent": null}',
        mutates=True,
    ),
    shown(
        endpoint=("DELETE", "/api/categories/{category_id}"),
        path=f"/api/categories/{ID}",
        mutates=True,
    ),
    *(
        shown(endpoint=("GET", "/api/budgets"), path=f"/api/budgets{query}", targets=targets)
        for query, targets in (
            ("", ()),
            (f"?month={THIS_MONTH}", ()),
            (f"?month={LAST_MONTH}", ()),
            ("?month=bad", ()),
            (f"?currency={VND_ID}", ()),
            (f"?currency={ID}", (Budget,)),
        )
    ),
    *(
        shown(
            endpoint=("PUT", "/api/budgets"),
            path="/api/budgets",
            body=json.dumps(body),
            mutates=True,
            targets=targets,
        )
        for body, targets in (
            (
                {
                    "month": f"{THIS_MONTH}-01",
                    "currency": VND_ID,
                    "only_this_month": False,
                    "budgets": [{"category": ID, "amount": "200000"}],
                },
                (Category,),
            ),
            (
                {
                    "month": f"{THIS_MONTH}-01",
                    "currency": ID,
                    "only_this_month": False,
                    "budgets": [
                        {
                            "category": "01a26cdb-d37f-7551-a269-f33a2b7be60b",
                            "amount": "200000",
                        }
                    ],
                },
                (Budget,),
            ),
        )
    ),
    shown(endpoint=("GET", "/api/ledger/review"), path="/api/ledger/review"),
    shown(endpoint=("GET", "/api/recurring"), path="/api/recurring"),
    *(
        shown(
            endpoint=("POST", "/api/recurring"),
            path="/api/recurring",
            body=json.dumps(body),
            mutates=True,
            targets=targets,
            differential_ignore=("id", "turns"),
        )
        for body, targets in (
            (
                {
                    "name": "Synthetic new repeat",
                    "flow": "expense",
                    "wallet": ID,
                    "category": "01a26cdb-d37f-7551-a269-f33a2b7be60b",
                    "amount": "45000",
                    "unit": "month",
                    "every": 1,
                    "first_on": TODAY,
                },
                (Wallet,),
            ),
            (
                {
                    "name": "Synthetic repeat category",
                    "flow": "expense",
                    "wallet": PUBLIC_WALLET,
                    "category": ID,
                    "amount": "45000",
                    "unit": "month",
                    "every": 1,
                    "first_on": TODAY,
                },
                (Category,),
            ),
        )
    ),
    shown(
        endpoint=("GET", "/api/recurring/{recurring_id}"),
        path=f"/api/recurring/{ID}",
        targets=(Recurring,),
    ),
    shown(
        endpoint=("PATCH", "/api/recurring/{recurring_id}"),
        path=f"/api/recurring/{ID}",
        body='{"name": "Synthetic edited repeat"}',
        mutates=True,
        targets=(Recurring,),
        differential_ignore=("turns",),
    ),
    shown(
        endpoint=("DELETE", "/api/recurring/{recurring_id}"),
        path=f"/api/recurring/{ID}",
        mutates=True,
        targets=(Recurring,),
    ),
    shown(
        endpoint=("POST", "/api/recurring/{recurring_id}/turns/{due_on}"),
        path=f"/api/recurring/{ID}/turns/{TODAY}",
        body=json.dumps({"action": "skip", "state": PUBLIC_REVIEW_STATE}),
        mutates=True,
        targets=(Recurring,),
    ),
    shown(
        endpoint=("POST", "/api/recurring/{recurring_id}/turns/{due_on}"),
        path=f"/api/recurring/{ID}/turns/{TODAY}",
        body=json.dumps({"action": "record", "state": PUBLIC_REVIEW_STATE}),
        mutates=True,
        targets=(Recurring,),
        differential_ignore=("entry", "state"),
    ),
    shown(
        endpoint=("POST", "/api/recurring/{recurring_id}/turns/{due_on}"),
        path=f"/api/recurring/{PUBLIC_RECURRING}/turns/{TODAY}",
        body=json.dumps({"action": "take", "state": PUBLIC_REVIEW_STATE, "entry": ID}),
        mutates=True,
        targets=(LedgerEntry,),
    ),
    shown(
        endpoint=("POST", "/api/recurring/{recurring_id}/turns/{due_on}"),
        path=f"/api/recurring/{ID}/turns/{SEVEN_DAYS_AGO}",
        body=json.dumps({"action": "reopen", "state": PUBLIC_REOPEN_STATE}),
        mutates=True,
        targets=(Recurring,),
    ),
    *(
        shown(endpoint=("GET", "/api/bank-mail"), path=f"/api/bank-mail{query}")
        for query in ("", "?skipped_page=2")
    ),
    BANK_MAIL_READ,
    shown(
        endpoint=("POST", "/api/bank-mail/{mail_id}"),
        path=f"/api/bank-mail/{ID}",
        body=json.dumps({"action": "skip", "state": PUBLIC_WAITING_MAIL_STATE}),
        mutates=True,
        targets=(BankMail,),
    ),
    shown(
        endpoint=("POST", "/api/bank-mail/{mail_id}"),
        path=f"/api/bank-mail/{ID}",
        body=json.dumps({"action": "reopen", "state": PUBLIC_SKIPPED_MAIL_STATE}),
        mutates=True,
        targets=(BankMail,),
    ),
    shown(
        endpoint=("POST", "/api/bank-mail/{mail_id}"),
        path=f"/api/bank-mail/{ID}",
        body=json.dumps(
            {
                "action": "record",
                "state": PUBLIC_WAITING_MAIL_STATE,
                "flow": "expense",
                "wallet": PUBLIC_WALLET,
                "category": "01a26cdb-d37f-7551-a269-f33a2b7be60b",
            }
        ),
        mutates=True,
        targets=(BankMail,),
    ),
    *(
        shown(
            endpoint=("POST", "/api/bank-mail/{mail_id}"),
            path=f"/api/bank-mail/{PUBLIC_WAITING_MAIL}",
            body=json.dumps(body),
            mutates=True,
            targets=targets,
        )
        for body, targets in (
            (
                {
                    "action": "record",
                    "state": PUBLIC_WAITING_MAIL_STATE,
                    "flow": "expense",
                    "wallet": ID,
                    "category": "01a26cdb-d37f-7551-a269-f33a2b7be60b",
                },
                (Wallet,),
            ),
            (
                {
                    "action": "record",
                    "state": PUBLIC_WAITING_MAIL_STATE,
                    "flow": "expense",
                    "wallet": PUBLIC_WALLET,
                    "category": ID,
                },
                (Category,),
            ),
            (
                {
                    "action": "record",
                    "state": PUBLIC_WAITING_MAIL_STATE,
                    "flow": "transfer",
                    "wallet": PUBLIC_WALLET,
                    "to_wallet": ID,
                },
                (Wallet,),
            ),
        )
    ),
    # Every PRIVATE name asked for in a kind that has no hidden entry: no match to show,
    # but the flags cover every kind (vault `find_duplicates`), so they differ by design.
    *(
        shown(
            endpoint=("POST", "/api/dedup"),
            path="/api/dedup",
            body=json.dumps({"text": NAME, "kind": kind}),
            differential_ignore=DEDUP_BY_DESIGN,
        )
        for kind in (
            "finance.wallet",
            "knowledge.note",
            "location.place",
            "feed.source",
            "feed.article",
        )
    ),
    *(
        shown(
            endpoint=("POST", "/api/search/module"),
            path="/api/search/module",
            body=json.dumps({"text": text, "module": module}),
        )
        for module, text in (
            ("finance", "synthetic wallet reserve"),
            ("knowledge", "synthetic kitchen guide"),
            ("location", "synthetic review"),
            ("location", "xuân hương"),
            ("feed", "synthetic rss"),
            ("feed", "synthetic feed summary"),
            ("feed", "feed-items.test"),
        )
    ),
    *(
        shown(endpoint=("GET", "/api/notes"), path=f"/api/notes{query}")
        for query in ("", "?favorite=true", f"?tags={ID}", f"?tags={SHARED_TAG_ID}&tags={ID}")
    ),
    shown(
        endpoint=("POST", "/api/notes"),
        path="/api/notes",
        body=json.dumps(
            {
                "names": [{"text": "Synthetic new note", "language": "en"}],
                "body": "synthetic new body",
            }
        ),
        mutates=True,
        differential_ignore=("id",),  # new on every call
    ),
    shown(endpoint=("GET", "/api/notes/{entry_id}"), path=f"/api/notes/{ID}"),
    # One of them links to the name of a hidden story (`factory._knowledge_notes`).
    shown(endpoint=("GET", "/api/notes/{entry_id}/page"), path=f"/api/notes/{ID}/page"),
    shown(
        endpoint=("PATCH", "/api/notes/{entry_id}"),
        path=f"/api/notes/{ID}",
        body='{"body": "synthetic changed body"}',
        mutates=True,
    ),
    # Collections: lists (with every id as a tag filter), search, dedup, detail, writes.
    *(
        Probe(
            endpoint=("GET", "/api/collections"),
            path=f"/api/collections{query}",
            returns_data=True,
        )
        for query in ("", "?favorite=true", f"?tags={ID}", f"?tags={SHARED_TAG_ID}&tags={ID}")
    ),
    Probe(
        endpoint=("POST", "/api/search/module"),
        path="/api/search/module",
        body=json.dumps({"text": "synthetic winter anthology", "module": "collection"}),
        returns_data=True,
    ),
    Probe(
        endpoint=("POST", "/api/dedup"),
        path="/api/dedup",
        body=json.dumps({"text": NAME, "kind": "collection.collection"}),
        returns_data=True,
        differential_ignore=DEDUP_BY_DESIGN,
    ),
    shown(
        endpoint=("POST", "/api/collections"),
        path="/api/collections",
        body=json.dumps(
            {
                "names": [{"text": "Synthetic new collection", "language": "en"}],
                "description": "synthetic new description",
            }
        ),
        mutates=True,
        differential_ignore=("id",),  # new on every call
    ),
    # One that fills itself: its count says nothing of the NSFW entries that meet the conditions.
    shown(
        endpoint=("POST", "/api/collections"),
        path="/api/collections",
        body=json.dumps(
            {
                "names": [{"text": "Synthetic new filled collection", "language": "en"}],
                "rule": {"kinds": ["fiction.fiction", "film.film"]},
            }
        ),
        mutates=True,
        differential_ignore=("id",),  # new on every call
    ),
    *(  # a tag of NSFW entries only is refused like a missing one, wanted or not
        shown(
            endpoint=("POST", "/api/collections"),
            path="/api/collections",
            body=json.dumps(
                {
                    "names": [{"text": "Synthetic new filled collection", "language": "en"}],
                    "rule": {"kinds": ["fiction.fiction"], key: [ID]},
                }
            ),
            targets=(Tag,),
            mutates=True,
            differential_ignore=("id",),  # new on every call
        )
        for key in ("tags", "without_tags")
    ),
    Probe(
        endpoint=("GET", "/api/collections/{entry_id}"),
        path=f"/api/collections/{ID}",
        returns_data=True,
    ),
    *(
        Probe(
            endpoint=("PATCH", "/api/collections/{entry_id}"),
            path=f"/api/collections/{ID}",
            body=body,
            returns_data=True,  # its name
            mutates=True,
        )
        for body in (
            '{"description": "synthetic changed description"}',
            '{"rule": {"kinds": ["fiction.fiction"]}}',  # refused for one filled by hand
        )
    ),
    *(  # as on create: a tag of NSFW entries only is refused like a missing one
        shown(
            endpoint=("PATCH", "/api/collections/{entry_id}"),
            path=f"/api/collections/{PUBLIC_FILLED}",
            body=json.dumps({"rule": {"kinds": ["fiction.fiction"], key: [ID]}}),
            targets=(Tag,),
            mutates=True,
        )
        for key in ("tags", "without_tags")
    ),
    # The other way round: an entry names the collections that show it.
    Probe(
        endpoint=("GET", "/api/entries/{entry_id}/collections"),
        path=f"/api/entries/{ID}/collections",
        returns_data=True,
    ),
    # An item shows when both ends do and have the same mark.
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
            returns_data=False,  # a normal collection takes no NSFW entry, with the PIN too
            differential=True,
            differential_ignore=("id",),  # the new link gets a fresh UUID on each request
            mutates=True,
        )
        # 3 appends after the two items shown: a mixed one is stored beside them.
        for order in ({}, {"position": 1}, {"position": 3})
    ),
    Probe(  # the control of the ones above: an NSFW collection does take an NSFW entry
        endpoint=("POST", "/api/collections/{entry_id}/items"),
        path=f"/api/collections/{PRIVATE_COLLECTION}/items",
        body=json.dumps({"entry": ID}),
        targets=(Entry,),
        returns_data=True,
        mutates=True,
    ),
    *(
        Probe(
            endpoint=("PATCH", "/api/collection-items/{item_id}"),
            path=f"/api/collection-items/{ID}",
            body=body,  # returns the current note when the item is visible
            returns_data=True,
            mutates=True,
        )
        # 1 moves the second item shown, which a hidden mixed one stands beside.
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
    LEAKY_SESSION_NOTES,
    *(
        shown(endpoint=("GET", "/api/places"), path=f"/api/places{query}")
        for query in (
            "",
            "?type=food&status=visited",
            f"?province={LAM_DONG_ID}",
            f"?country={JAPAN_ID}",
            f"?tags={SHARED_TAG_ID}",
            f"?tags={ID}",
        )
    ),
    shown(
        endpoint=("POST", "/api/places"),
        path="/api/places",
        body=json.dumps(
            {
                "names": [{"text": "Synthetic new place", "language": "en"}],
                "street": "Synthetic new street",
                "price": "45.000",
                "review": "Synthetic new review",
            }
        ),
        mutates=True,
        differential_ignore=("id",),  # new on every call
    ),
    shown(endpoint=("GET", "/api/places/{entry_id}"), path=f"/api/places/{ID}"),
    *(
        # A POST only to keep coordinates out of addresses. Marked as a write all the same,
        # so the scan also checks that it changes nothing hidden.
        shown(
            endpoint=("POST", "/api/places/nearby"),
            path="/api/places/nearby",
            body=body,
            mutates=True,
        )
        for body in (
            # next to the synthetic place in Đà Lạt, then from a place by its id
            '{"coordinates": "11.930501, 108.447901", "radius_km": 30}',
            f'{{"place": "{ID}", "radius_km": 30}}',
        )
    ),
    shown(
        endpoint=("PATCH", "/api/places/{entry_id}"),
        path=f"/api/places/{ID}",
        body='{"status": "want", "price": "50.000 - 80.000"}',
        mutates=True,
    ),
    *(
        probe
        for path in ("/api/feed/sources", "/api/feed/articles")
        for probe in (
            *(
                shown(endpoint=("GET", path), path=f"{path}{query}")
                for query in (
                    "",
                    "?favorite=true",
                    f"?tags={ID}",
                    f"?tags={SHARED_TAG_ID}&tags={ID}",
                )
            ),
            shown(
                endpoint=("POST", path),
                path=path,
                body=json.dumps(
                    {
                        "names": [{"text": "Synthetic added feed", "language": "en"}],
                        "url": "https://added-feed.test/new",
                    }
                ),
                mutates=True,
                differential_ignore=("id",),  # new on every call
            ),
            shown(endpoint=("GET", f"{path}/{{entry_id}}"), path=f"{path}/{ID}"),
            shown(
                endpoint=("PATCH", f"{path}/{{entry_id}}"),
                path=f"{path}/{ID}",
                body='{"url": "https://edited-feed.test/new"}',
                mutates=True,
            ),
        )
    ),
    shown(endpoint=("GET", "/api/feed/items"), path="/api/feed/items"),
    shown(
        endpoint=("GET", "/api/feed/items"),
        path=f"/api/feed/items?source={ID}",
        targets=(Source,),
    ),
    shown(endpoint=("GET", "/api/feed/items"), path="/api/feed/items?read=false"),
    shown(
        endpoint=("POST", "/api/feed/items/read"),
        path="/api/feed/items/read",
        body=json.dumps({"item_ids": [ID], "read": True}),
        mutates=True,
        targets=(Item,),
    ),
    shown(
        endpoint=("POST", "/api/feed/items/save"),
        path="/api/feed/items/save",
        body=json.dumps({"item_ids": [ID]}),
        mutates=True,
        targets=(Item,),
        # The UUID is new on each rolled-back save; the message still has the saved count.
        differential_ignore=("saved",),
    ),
    *(
        shown(
            endpoint=("POST", "/api/feed/fetch"),
            path="/api/feed/fetch",
            body=json.dumps({"source_ids": ids}),
            mutates=True,
            targets=(Source,),
        )
        for ids in ([], [ID])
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
    shown(endpoint=("GET", "/"), path="/"),
    shown(endpoint=("GET", "/"), path="/?state=wrong&code=x"),
]

# A module's own routes read its own records by id: the full id matrix there, one id
# of every other kind (cross-kind ids must still look missing). Keeps the scan's cost
# growing per module, not per module squared. Exact routes only: a new route gets
# every id until it is listed here, and a listed probe must reach PRIVATE ids of its
# targets, or any id of a `NEVER_HIDDEN` one (`scan.probe_ids` checks it).
ENTRY_ROUTES = (
    "/api/entries/{entry_id}", "/api/entries/{entry_id}/names", "/api/entries/{entry_id}/tags",
    "/api/entries/{entry_id}/tags/{tag_id}", "/api/entries/{entry_id}/trash",
    "/api/entries/{entry_id}/rating", "/api/entries/{entry_id}/favorite",
    "/api/entries/{entry_id}/nsfw", "/api/entries/{entry_id}/collections",
    "/api/trash/{entry_id}", "/api/trash/{entry_id}/restore",
)  # fmt: skip
ROUTE_TARGETS: dict[str, tuple[type[Model], ...]] = {
    **dict.fromkeys(ENTRY_ROUTES, (Entry,)),
    "/api/names/{name_id}": (EntryName,),
    "/api/names/{name_id}/primary": (EntryName,),
    "/api/entries/{entry_id}/arcs": (Fiction, Film),
    "/api/arcs/{arc_id}": (WorkArc,),
    "/api/fiction/{entry_id}": (Fiction,),
    "/api/fiction/{entry_id}/next-chapter": (Fiction,),
    "/api/fiction/{entry_id}/chapters": (Fiction,),
    "/api/chapters/{chapter_id}": (Chapter,),
    "/api/film/{entry_id}": (Film,),
    "/api/film/{entry_id}/episodes": (Film,),
    "/api/episodes/{episode_id}": (Episode,),
    "/api/people/{entry_id}": (Person,),
    "/api/works/{work_id}/credits": (Fiction, Film),
    "/api/credits/{credit_id}": (Credit,),
    "/api/people/{entry_id}/works": (Person,),
    "/api/accounts/{entry_id}": (Account,),
    "/api/accounts/{entry_id}/decisions": (Account,),
    "/api/decisions/{decision_id}": (FollowDecision,),
    "/api/people/{entry_id}/accounts": (Person,),
    "/api/platforms/{platform_id}": (Platform,),
    "/api/wallets/{entry_id}": (Wallet,),
    "/api/wallets/{entry_id}/checks": (Wallet,),
    "/api/wallets/{entry_id}/checks/{check_id}": (WalletCheck,),
    "/api/ledger/{entry_id}": (LedgerEntry,),
    "/api/categories/{category_id}": (Category,),
    "/api/notes/{entry_id}": (Note,),
    "/api/notes/{entry_id}/page": (Note,),
    "/api/places/{entry_id}": (Place,),
    "/api/places/nearby": (Place,),
    "/api/feed/sources/{entry_id}": (Source,),
    "/api/feed/articles/{entry_id}": (Article,),
    "/api/collections/{entry_id}": (Collection,),
    "/api/collections/{entry_id}/items": (Collection,),
    "/api/collection-items/{item_id}": (CollectionItem,),
    "/api/media/{media_id}": (Media,),
    "/api/media/{media_id}/file": (Media,),
    "/api/media/{media_id}/small": (Media,),
    "/api/media/trash/{media_id}": (Media,),
    "/api/media/trash/{media_id}/restore": (Media,),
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
    "/admin/": "scanned page by page by test_admin_canary, which takes the models from the "
    "admin's registry and the pages from its URLs",
}
ALLOWLIST = {
    ("GET", "/api/"): "ninja's API root: not a page",
    ("POST", "/api/auth/login"): "changes the session (login): tested in apps/users",
    ("POST", "/api/auth/logout"): "ends the session: tested in apps/users",
    ("POST", "/api/privacy/unlock"): "changes the mode: tested in apps/users",
    ("POST", "/api/privacy/lock"): "changes the mode: tested in apps/users",
    ("GET", "/privacy/lock/"): "POST-only page that changes the mode: tested in apps/users",
}
