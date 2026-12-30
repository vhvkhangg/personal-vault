"""The canary scan (docs/privacy.md → How it is tested).

Calls every probe in PUBLIC mode under several session states and reports any response
whose headers, cookies or body contain PRIVATE text (the canary as written and as
normalised, PRIVATE aliases) or a PRIVATE id, where a PRIVATE id answers differently from
an id that matches nothing, or where a write changed a PRIVATE row.

The full matrix (every id, every name) runs in the logged-in PUBLIC state. The other states
differ only in how the users middleware decides the mode, so they run one PRIVATE id and one
name per probe (an architecture test keeps the session keys inside `users`).

A path under `/api/` is PUBLIC whatever the session says, so its probes run logged out, with the
PIN closed and with the PIN open. The broken sessions (garbage, expired, restart) decide only the
other pages, and whether the NSFW section (`/api/nsfw/`, the same operations) is closed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models, transaction
from django.db.models import Q
from django.http import HttpResponseBase
from django.test import Client
from django.urls import URLResolver, get_resolver
from django.utils import timezone

from apps.assistant import answers
from apps.assistant.selectors import SearchScope
from apps.media.models import Media
from apps.people.links import read
from apps.users import selectors as user_selectors
from apps.users import services as user_services
from apps.vault.models import Entry, EntryName, SyncChange, Tag, TagGroup
from apps.vault.selectors import in_trash
from config.api import api
from shared.privacy import PrivacyMode
from shared.text import normalize_name
from tests.canary.factory import CANARY, NORMAL_MARKER, Fixtures
from tests.canary.probes import (
    ANSWER_ID,
    ANSWER_PATH,
    ASSISTANT_ANSWER,
    ASSISTANT_ANSWER_ACTIONS,
    ASSISTANT_ANSWER_LIST,
    ASSISTANT_ANSWER_PROBES,
    ASSISTANT_MUST_HAVE,
    ASSISTANT_MUST_NOT_HAVE,
    ASSISTANT_QUESTION,
    ID,
    LAST_MONTH,
    NAME,
    NEVER_HIDDEN,
    PRIVATE_COLLECTION,
    PUBLIC_COLLECTION,
    PUBLIC_ENTRY,
    PUBLIC_FILLED,
    PUBLIC_PERSON,
    PUBLIC_RECURRING,
    PUBLIC_REOPEN_STATE,
    PUBLIC_REVIEW_STATE,
    PUBLIC_SKIPPED_MAIL_STATE,
    PUBLIC_WAITING_MAIL,
    PUBLIC_WAITING_MAIL_STATE,
    PUBLIC_WALLET,
    PUBLIC_WORK,
    SEVEN_DAYS_AGO,
    THIS_MONTH,
    THIS_YEAR,
    TODAY,
    Probe,
)
from tests.helpers import unlock

SESSION_STATES = ("anonymous", "garbage", "expired", "restart", "public")
API_STATES = ("anonymous", "public", "open")
API_PATH, SECTION_PATH = "/api/", "/api/nsfw/"
WRITE_LEAK = "PUBLIC write changed a PRIVATE record"
# Django pages under /api/ that are not API operations (the schema lists those).
NON_OPERATION_API_PAGES = {"api/", "api/docs", "api/openapi.json"}


def url_patterns() -> set[str]:
    def walk(patterns: Iterable[object], prefix: str) -> Iterator[str]:
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                yield from walk(pattern.url_patterns, prefix + str(pattern.pattern))
            else:
                yield prefix + str(pattern.pattern)  # type: ignore[attr-defined]

    return set(walk(get_resolver().url_patterns, ""))


def endpoints() -> set[tuple[str, str]]:
    """Every (METHOD, path) the app answers: API operations from the OpenAPI schema
    (one per method), API routes hidden from the schema and other pages from the URL
    resolver (as GET). The NSFW section has the same operations (`test_canary.py` compares
    the two), so each is listed once, by its normal path."""
    schema_paths = api.get_openapi_schema()["paths"]
    operations = {(method.upper(), path) for path, item in schema_paths.items() for method in item}
    pages = set()
    for pattern in url_patterns():
        if f"/{pattern}".startswith(SECTION_PATH):
            continue
        if not pattern.startswith("api/") or pattern in NON_OPERATION_API_PAGES:
            pages.add(("GET", f"/{pattern}"))
            continue
        # An API route left out of the schema (include_in_schema=False) still answers:
        # list it under the schema spelling so it needs a probe too.
        spelled = "/" + re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", pattern)
        if spelled not in schema_paths:
            pages.add(("GET", spelled))
    return operations | pages


def set_state(state: str, owner: Client) -> Client:
    """Put the owner's session into one state (before every request: the middleware clears
    stale keys after the first one). Every state is PUBLIC but `open`, the PIN entered."""
    if state == "anonymous":
        return Client()
    session = owner.session
    if state == "garbage":
        session[user_selectors.UNLOCKED_AT_KEY] = "not a time"
        session[user_selectors.LAST_ACTION_KEY] = ["garbage"]
        session[user_selectors.PROCESS_KEY] = 123
    elif state in ("open", "restart"):  # unlocked and active, here or in another app process
        now_iso = user_services.clock.now().isoformat()
        session[user_selectors.UNLOCKED_AT_KEY] = now_iso
        session[user_selectors.LAST_ACTION_KEY] = now_iso
        session[user_selectors.PROCESS_KEY] = (
            user_selectors.PROCESS_ID if state == "open" else "previous-process-id"
        )
    elif state == "expired":  # unlocked in this process, idle for 11 minutes
        idle = (user_services.clock.now() - timedelta(minutes=11)).isoformat()
        session[user_selectors.UNLOCKED_AT_KEY] = idle
        session[user_selectors.LAST_ACTION_KEY] = idle
        session[user_selectors.PROCESS_KEY] = user_selectors.PROCESS_ID
    else:
        session.pop(user_selectors.UNLOCKED_AT_KEY, None)
        session.pop(user_selectors.LAST_ACTION_KEY, None)
        session.pop(user_selectors.PROCESS_KEY, None)
    session.save()
    return owner


@dataclass(frozen=True)
class Request:
    path: str
    body: str | None
    probe_id: UUID | None  # the id put into the path or body, if the probe takes one


def in_section(request: Request) -> Request:
    """The same request to the NSFW section. A page outside the API has no such address."""
    if not request.path.startswith(API_PATH):
        return request
    return replace(request, path=SECTION_PATH + request.path.removeprefix(API_PATH))


def all_ids(fixtures: Fixtures) -> list[UUID]:
    return [*fixtures.private_ids, *fixtures.public_ids, fixtures.missing_id]


def _takes_id(probe: Probe) -> bool:
    return ID in probe.path or (probe.body is not None and ID in probe.body)


def _base_sample_ids(fixtures: Fixtures) -> list[UUID]:
    private = fixtures.private_ids
    picks = [
        Entry.objects.filter(pk__in=private, deleted_at__isnull=True)
        .values_list("pk", flat=True)
        .first(),
        Entry.objects.filter(pk__in=private, deleted_at__isnull=False)
        .values_list("pk", flat=True)
        .first(),
        EntryName.objects.filter(pk__in=private).values_list("pk", flat=True).first(),
        Tag.objects.filter(pk__in=private).values_list("pk", flat=True).first(),
    ]
    if None in picks:
        raise ValueError("the fixtures lack a PRIVATE id for one of the sampled roles")
    for model, lookup in _entry_owned_models():
        owner = "" if lookup == "pk" else f"{lookup}__"
        live = {f"{owner}deleted_at__isnull": True}
        rows = model._default_manager.filter(pk__in=private, **live)
        picks.append(rows.values_list("pk", flat=True).first())
    unique = dict.fromkeys(pick for pick in picks if pick is not None)
    return [*unique, fixtures.missing_id]


def sample_ids(fixtures: Fixtures, *, targets: Sequence[type[models.Model]] = ()) -> list[UUID]:
    """One PRIVATE id per role (a live entry, a trashed entry, a name, a tag, a live row
    of every entry type and child model that has one, and the first PRIVATE id of each
    target model) plus the unknown id, cached on `fixtures.probe_ids`."""
    if () not in fixtures.probe_ids:
        fixtures.probe_ids[()] = _base_sample_ids(fixtures)
    base = fixtures.probe_ids[()]
    if not targets:
        return base
    key = ("sample", *sorted(model._meta.label for model in targets))
    if key not in fixtures.probe_ids:
        extras = [
            pk
            for model in targets
            if (
                pk := model._default_manager.filter(pk__in=fixtures.private_ids)
                .order_by("pk")
                .values_list("pk", flat=True)
                .first()
            )
            is not None
        ]
        fixtures.probe_ids[key] = list(dict.fromkeys([*base[:-1], *extras, fixtures.missing_id]))
    return fixtures.probe_ids[key]


def requests(
    probe: Probe,
    *,
    ids: Sequence[UUID],
    names: Sequence[str],
    public_entry: UUID,
    public_person: UUID | None,
    public_work: UUID | None = None,
    public_wallet: UUID | None = None,
    public_recurring: UUID | None = None,
    public_review_state: str = "",
    public_reopen_state: str = "",
    public_waiting_mail: UUID | None = None,
    public_waiting_mail_state: str = "",
    public_skipped_mail_state: str = "",
    public_collection: UUID | None = None,
    private_collection: UUID | None = None,
    public_filled: UUID | None = None,
) -> list[Request]:
    """One request per id when the path or body takes one, one per name when the body
    takes one (a probe takes ids or names, never both). `{public_entry}` is one fixed
    PUBLIC entry, for paths that take a second id (an entry's tag)."""
    probe = replace(probe, path=probe.path.replace(PUBLIC_ENTRY, str(public_entry)))
    today = timezone.localdate(user_services.clock.now())
    prev_month = today.replace(day=1) - timedelta(days=1)
    for token, value in (
        (TODAY, today.isoformat()),
        (SEVEN_DAYS_AGO, (today - timedelta(days=7)).isoformat()),
        (THIS_MONTH, f"{today:%Y-%m}"),
        (LAST_MONTH, f"{prev_month:%Y-%m}"),
        (THIS_YEAR, f"{today:%Y}"),
        (PUBLIC_REVIEW_STATE, public_review_state),
        (PUBLIC_REOPEN_STATE, public_reopen_state),
        (PUBLIC_WAITING_MAIL_STATE, public_waiting_mail_state),
        (PUBLIC_SKIPPED_MAIL_STATE, public_skipped_mail_state),
    ):
        if token in f"{probe.path} {probe.body}":
            body = probe.body.replace(token, value) if probe.body else None
            probe = replace(probe, path=probe.path.replace(token, value), body=body)
    if PUBLIC_WAITING_MAIL in f"{probe.path} {probe.body}":
        assert public_waiting_mail is not None
        mail_id = str(public_waiting_mail)
        body = probe.body.replace(PUBLIC_WAITING_MAIL, mail_id) if probe.body else None
        probe = replace(probe, path=probe.path.replace(PUBLIC_WAITING_MAIL, mail_id), body=body)
    if PUBLIC_RECURRING in f"{probe.path} {probe.body}":
        assert public_recurring is not None
        rec = str(public_recurring)
        body = probe.body.replace(PUBLIC_RECURRING, rec) if probe.body else None
        probe = replace(probe, path=probe.path.replace(PUBLIC_RECURRING, rec), body=body)
    if probe.body is not None and PUBLIC_ENTRY in probe.body:
        probe = replace(probe, body=probe.body.replace(PUBLIC_ENTRY, str(public_entry)))
    if PUBLIC_PERSON in f"{probe.path} {probe.body}":
        person = str(public_person)  # `{public_person}`: one fixed PUBLIC person
        body = probe.body.replace(PUBLIC_PERSON, person) if probe.body else None
        probe = replace(probe, path=probe.path.replace(PUBLIC_PERSON, person), body=body)
    if PUBLIC_WORK in f"{probe.path} {probe.body}":
        work = str(public_work)  # `{public_work}`: one fixed PUBLIC story
        body = probe.body.replace(PUBLIC_WORK, work) if probe.body else None
        probe = replace(probe, path=probe.path.replace(PUBLIC_WORK, work), body=body)
    if PUBLIC_WALLET in f"{probe.path} {probe.body}":
        assert public_wallet is not None
        wallet = str(public_wallet)
        body = probe.body.replace(PUBLIC_WALLET, wallet) if probe.body else None
        probe = replace(probe, path=probe.path.replace(PUBLIC_WALLET, wallet), body=body)
    if PUBLIC_COLLECTION in probe.path:
        assert public_collection is not None
        probe = replace(probe, path=probe.path.replace(PUBLIC_COLLECTION, str(public_collection)))
    if PRIVATE_COLLECTION in probe.path:
        assert private_collection is not None
        probe = replace(probe, path=probe.path.replace(PRIVATE_COLLECTION, str(private_collection)))
    if PUBLIC_FILLED in probe.path:
        assert public_filled is not None
        probe = replace(probe, path=probe.path.replace(PUBLIC_FILLED, str(public_filled)))
    takes_id, takes_name = _takes_id(probe), probe.body is not None and NAME in probe.body
    if takes_id and takes_name:
        raise ValueError(f"probe {probe.endpoint} takes both an id and a name")
    if takes_id:
        if not ids:
            raise ValueError(f"probe {probe.endpoint} takes an id but got none")
        return [
            Request(
                probe.path.replace(ID, str(i)),
                probe.body.replace(ID, str(i)) if probe.body else None,
                i,
            )
            for i in ids
        ]
    if takes_name:
        if not names:
            raise ValueError(f"probe {probe.endpoint} takes a name but got none")
        assert probe.body is not None
        # json.dumps escapes quotes and backslashes, so the body stays valid JSON.
        return [
            Request(probe.path, probe.body.replace(NAME, json.dumps(n)[1:-1]), None) for n in names
        ]
    return [Request(probe.path, probe.body, None)]


def probe_ids(probe: Probe, fixtures: Fixtures) -> list[UUID]:
    """Every id for a probe without targets; for one with targets, every id of those
    models (each PRIVATE variant) plus one of every other kind and the unknown id. A route
    must reach a PRIVATE id of its models, or any fixture for models nothing hides."""
    everything = all_ids(fixtures)
    if not probe.targets:
        return everything
    key = tuple(sorted(model._meta.label for model in probe.targets))
    if key not in fixtures.probe_ids:
        own = {
            pk
            for model in probe.targets
            for pk in model._default_manager.filter(pk__in=everything).values_list("pk", flat=True)
        }
        never_hidden = set(probe.targets) <= NEVER_HIDDEN
        if not own & set(fixtures.public_ids if never_hidden else fixtures.private_ids):
            raise ValueError(f"targets {key} reach no fixture they should: wrong route mapping?")
        chosen = [i for i in everything if i in own] + sample_ids(fixtures)
        fixtures.probe_ids[key] = list(dict.fromkeys(chosen))
    return fixtures.probe_ids[key]


def warm_probe_ids(probes: Iterable[Probe], fixtures: Fixtures) -> None:
    """Work out `sample_ids()` and every target's id lists once while all fixtures exist."""
    sample_ids(fixtures)
    for probe in probes:
        if not _takes_id(probe) or not probe.targets:
            continue
        probe_ids(probe, fixtures)
        sample_ids(fixtures, targets=probe.targets)


def all_requests(probe: Probe, fixtures: Fixtures) -> list[Request]:
    return requests(
        probe,
        ids=probe_ids(probe, fixtures) if _takes_id(probe) else (),
        names=fixtures.private_names,
        public_entry=fixtures.public_ids[0],
        public_person=fixtures.public_person,
        public_work=fixtures.public_work,
        public_wallet=fixtures.public_wallet,
        public_recurring=fixtures.public_recurring,
        public_review_state=fixtures.public_review_state,
        public_reopen_state=fixtures.public_reopen_state,
        public_waiting_mail=fixtures.public_waiting_mail,
        public_waiting_mail_state=fixtures.public_waiting_mail_state,
        public_skipped_mail_state=fixtures.public_skipped_mail_state,
        public_collection=fixtures.public_collection,
        private_collection=fixtures.private_collection,
        public_filled=fixtures.public_filled,
    )


def sampled_requests(probe: Probe, fixtures: Fixtures) -> list[Request]:
    return requests(
        probe,
        ids=sample_ids(fixtures, targets=probe.targets) if _takes_id(probe) else (),
        names=fixtures.private_names[:1],
        public_entry=fixtures.public_ids[0],
        public_person=fixtures.public_person,
        public_work=fixtures.public_work,
        public_wallet=fixtures.public_wallet,
        public_recurring=fixtures.public_recurring,
        public_review_state=fixtures.public_review_state,
        public_reopen_state=fixtures.public_reopen_state,
        public_waiting_mail=fixtures.public_waiting_mail,
        public_waiting_mail_state=fixtures.public_waiting_mail_state,
        public_skipped_mail_state=fixtures.public_skipped_mail_state,
        public_collection=fixtures.public_collection,
        private_collection=fixtures.private_collection,
        public_filled=fixtures.public_filled,
    )


def send(client: Client, probe: Probe, request: Request) -> Any:  # test response
    if not probe.mutates:
        return _request(client, probe, request)
    with transaction.atomic():  # a savepoint inside the test's transaction
        response = _request(client, probe, request)
        transaction.set_rollback(True)
    return response


def _entry_owned_models() -> list[tuple[type[models.Model], str]]:
    """Every model whose rows belong to an entry, with the lookup to the entry id: entry
    types themselves (`pk`) and records with a foreign key to an entry type."""
    found: list[tuple[type[models.Model], str]] = []
    for model in django_apps.get_models():
        if issubclass(model, Entry):
            found.append((model, "pk"))
            # Its links to other entries too (an account's person): a PUBLIC row that
            # points at a PRIVATE entry belongs to that entry as well.
            fields = [f for f in model._meta.concrete_fields if not f.primary_key]
        else:
            fields = list(model._meta.concrete_fields)
        for field in fields:
            related = field.related_model
            to_one = field.many_to_one or field.one_to_one
            if to_one and isinstance(related, type) and issubclass(related, Entry):
                found.append((model, field.name))
    return found


def _private_rows(fixtures: Fixtures) -> list[tuple[type[models.Model], list[Any]]]:
    """Every column of every row that belongs to a PRIVATE fixture entry (in every app, so
    a module's tables are watched with no change here), plus the PRIVATE-only groups and
    their tags."""
    entries = Entry.objects.filter(pk__in=fixtures.private_ids).values("pk")
    groups = TagGroup.objects.filter(pk__in=fixtures.private_ids).values("pk")
    snapshots: list[tuple[type[models.Model], list[Any]]] = []
    for model, lookup in _entry_owned_models():
        rows = model._default_manager.filter(**{f"{lookup}__in": entries}).order_by("pk")
        if issubclass(model, Entry) and lookup != "pk":
            # An entry's link column (an account's person): only the link belongs to the
            # PRIVATE entry it names; the row's other columns are the PUBLIC entry's own.
            snapshots.append((model, list(rows.values("id", f"{lookup}_id"))))
        else:
            snapshots.append((model, list(rows.values())))
    tags = Tag.objects.filter(Q(group__in=groups) | Q(pk__in=fixtures.private_ids))
    for queryset in (
        TagGroup.objects.filter(pk__in=groups),
        tags,
        Media.objects.filter(pk__in=fixtures.private_ids),
    ):
        snapshots.append((queryset.model, list(queryset.order_by("pk").values())))
    return snapshots


def _link_ends(model: type[models.Model]) -> list[str]:
    """The columns of a row that point at entries; two or more make it a link row."""
    return [
        field.attname
        for field in model._meta.concrete_fields
        if (field.many_to_one or field.one_to_one)
        and isinstance(field.related_model, type)
        and issubclass(field.related_model, Entry)
    ]


def _gone_with_a_purged_end(
    model: type[models.Model], row: dict[str, Any], *, purgeable: set[Any]
) -> bool:
    """The one PRIVATE-row change a PUBLIC write may make (owner, 2026-11-27): purging a
    PUBLIC entry deletes its links, including those to hidden entries, with the same
    answer as when there are none (docs/privacy.md → Writes in PUBLIC mode). Only an end
    that was in the PUBLIC trash before the request counts as purged."""
    ends = set(_link_ends(model))
    # The entries this row joins: its link columns, and an entry row's own id (a row of
    # only `id` and one link column is an entry's link snapshot, see `_private_rows`).
    ids = {
        value
        for key, value in row.items()
        if key in ends or (key == "id" and issubclass(model, Entry))
    }
    ids.discard(None)
    if len(ids) < 2 and model is not Media:
        return False
    gone = ids - set(Entry.objects.filter(pk__in=ids).values_list("pk", flat=True))
    return bool(gone) and gone <= purgeable


def _purgeable() -> set[Any]:
    """Entries a PUBLIC-mode request may purge: those in the trash that PUBLIC mode sees."""
    return set(in_trash(Entry.objects.all(), mode=PrivacyMode.PUBLIC).values_list("pk", flat=True))


def _damaged(
    before: list[tuple[type[models.Model], list[Any]]],
    after: list[tuple[type[models.Model], list[Any]]],
    *,
    purgeable: set[Any],
) -> bool:
    for (model, old), (_, new) in zip(before, after, strict=True):
        old_by_pk = {row["id"]: row for row in old if "id" in row}
        for row in new:
            if row in old:
                continue
            previous = old_by_pk.get(row.get("id"))
            if previous is None or not _cleared_purged_link(model, previous, row, purgeable):
                return True  # a PRIVATE row added or changed
        kept = {row.get("id") for row in new}
        removed = (row for row in old if row not in new and row.get("id") not in kept)
        if not all(_gone_with_a_purged_end(model, row, purgeable=purgeable) for row in removed):
            return True
    return False


def _cleared_purged_link(
    model: type[models.Model], old: dict[str, Any], new: dict[str, Any], purgeable: set[Any]
) -> bool:
    """The same exception for a link held in a column (`SET_NULL`): the only change is an
    entry column cleared because the entry it named was purged (docs/privacy.md)."""
    changed = {key for key in old if old[key] != new.get(key)}
    ends = set(_link_ends(model))
    if not changed or not changed <= ends:
        return False
    gone = {old[key] for key in changed}
    return (
        all(new[key] is None for key in changed)
        and gone <= purgeable
        and not (Entry.objects.filter(pk__in=gone).exists())
    )


def _send_watching(
    client: Client, probe: Probe, request: Request, fixtures: Fixtures
) -> tuple[Any, bool]:
    """Like `send`, and for a write also whether it changed any PRIVATE row, or recorded
    a sync change naming a PRIVATE record: a PUBLIC-mode write must leave PRIVATE data
    alone, and the rollback would otherwise hide it."""
    if not probe.mutates:
        return _request(client, probe, request), False
    with transaction.atomic():
        before, purgeable = _private_rows(fixtures), _purgeable()
        known = set(SyncChange.objects.values_list("id", flat=True))
        response = _request(client, probe, request)
        changed = _damaged(before, _private_rows(fixtures), purgeable=purgeable)
        recorded = SyncChange.objects.exclude(id__in=known).filter(
            entity_id__in=fixtures.private_ids
        )
        changed = changed or recorded.exists()
        transaction.set_rollback(True)
    return response, changed


def _request(client: Client, probe: Probe, request: Request) -> Any:
    if probe in ASSISTANT_ANSWER_PROBES:
        answers._jobs.clear()
        if probe is ASSISTANT_ANSWER_LIST:
            answers.start_answer(NORMAL_MARKER, scope=SearchScope.ALL, page_id=None)
        if probe in ASSISTANT_ANSWER_ACTIONS:
            response = client.post(
                ANSWER_PATH, {"question": ASSISTANT_QUESTION}, content_type="application/json"
            )
            job_id = (
                response.json()["id"]
                if response.status_code == 202
                else "00000000-0000-0000-0000-000000000000"
            )
            request = replace(request, path=request.path.replace(ANSWER_ID, job_id))
    method = probe.endpoint[0].lower()
    headers = dict(probe.headers)
    if method == "get":
        return client.get(request.path, headers=headers)
    data = request.body or "{}"
    if probe.multipart_files:
        parts = json.loads(data)
        for field, name, content in probe.multipart_files:
            parts.setdefault(field, []).append(SimpleUploadedFile(name, content))
        return getattr(client, method)(request.path, data=parts, headers=headers)
    return getattr(client, method)(
        request.path, data=data, content_type="application/json", headers=headers
    )


def _scanned(probe: Probe, request: Request, response: HttpResponseBase) -> bytes:
    """The response text to search for secrets. For a probe that echoes its input, only
    the `prefill` values read from the pasted text are blanked; every other field, and a
    prefill value that is not the paste, is searched as is."""
    answer_echo = (
        probe in (ASSISTANT_ANSWER, ASSISTANT_MUST_HAVE, ASSISTANT_MUST_NOT_HAVE)
        or probe in ASSISTANT_ANSWER_ACTIONS
    )
    if not answer_echo and not (probe.echoes_input and request.body):
        return _text(response)
    content = getattr(response, "content", None)  # a streamed answer has none
    try:
        data = json.loads(content) if isinstance(content, bytes) else None
    except ValueError:
        data = None
    if data is None:
        return _text(response)
    if answer_echo and isinstance(data, dict):
        if probe is ASSISTANT_MUST_HAVE:
            if data.get("must_have") == [CANARY]:
                data["must_have"] = []
        elif probe is ASSISTANT_MUST_NOT_HAVE:
            if data.get("must_not_have") == [CANARY]:
                data["must_not_have"] = []
        else:
            # Only blank the supplied question, including its final line in the echo writer.
            # An occurrence in the source blocks, citations or tags is still a leak.
            if data.get("question") == ASSISTANT_QUESTION:
                data["question"] = ""
            suffix = "\n\nCâu hỏi: " + ASSISTANT_QUESTION
            if isinstance(data.get("text"), str):
                data["text"] = data["text"].removesuffix(suffix)
    prefill = data.get("prefill") if isinstance(data, dict) else None
    if isinstance(prefill, dict) and request.body:
        pasted = str(json.loads(request.body).get("text", ""))
        reading = read(pasted)
        echoes = {pasted, reading.handle, reading.external_id, reading.url, reading.name}
        data["prefill"] = {k: (None if v in echoes else v) for k, v in prefill.items()}
    headers = "\n".join(f"{name}: {value}" for name, value in response.items())
    body = json.dumps(data, ensure_ascii=False)
    return f"{headers}\n{response.cookies.output()}\n{body}\n{json.dumps(data)}".encode()


def _text(response: HttpResponseBase) -> bytes:
    """Headers, cookies and body; a JSON body also re-encoded without \\u escapes, so
    PRIVATE text in any script (CJK aliases) is found as written."""
    headers = "\n".join(f"{name}: {value}" for name, value in response.items())
    cookies = response.cookies.output()
    body = b"".join(response.streaming_content) if response.streaming else response.content  # type: ignore[attr-defined]
    text = body.decode(errors="replace")
    try:
        readable = json.dumps(json.loads(text), ensure_ascii=False)
    except ValueError:
        readable = ""
    return f"{headers}\n{cookies}\n".encode() + body + b"\n" + readable.encode()


@dataclass
class Leak:
    state: str
    request: str
    reason: str

    def __str__(self) -> str:
        return f"[{self.state}] {self.request}: {self.reason}"


def _secrets(fixtures: Fixtures) -> list[str]:
    """Text that must never reach a PUBLIC answer: the canary as written and as stored
    normalised (names, tags, search documents), PRIVATE texts without the canary (CJK
    aliases), and every PRIVATE id in both spellings."""
    ids = [*fixtures.private_ids, *fixtures.secret_ids]
    plain = [name for name in fixtures.private_names if CANARY not in name]
    return [CANARY, normalize_name(CANARY), *plain, *(str(i) for i in ids), *(i.hex for i in ids)]


def scan_public(
    probes: Iterable[Probe],
    fixtures: Fixtures,
    owner: Client,
    *,
    states: Sequence[str] | None = None,
) -> list[Leak]:
    """`states`: those of each probe's own path when left out."""
    leaks: list[Leak] = []
    secrets = _secrets(fixtures)
    probes = list(probes)
    for state in states or dict.fromkeys([*SESSION_STATES, *API_STATES]):
        build = all_requests if state == "public" else sampled_requests
        for probe in probes:
            own = API_STATES if probe.path.startswith(API_PATH) else SESSION_STATES
            if states is None and state not in own:
                continue
            answers: dict[UUID, tuple[int, bytes]] = {}
            for request in build(probe, fixtures):
                client = set_state(state, owner)
                response, damaged = _send_watching(client, probe, request, fixtures)
                if request.probe_id is not None:
                    answers[request.probe_id] = (response.status_code, response.content)
                label = f"{probe.endpoint[0]} {request.path} {request.body or ''}".rstrip()
                text = _scanned(probe, request, response)
                leaks += [
                    Leak(state, label, f"contains {s!r}") for s in secrets if s.encode() in text
                ]
                if damaged:
                    leaks.append(Leak(state, label, WRITE_LEAK))
            if answers:
                missing = answers[fixtures.missing_id]
                leaks += [
                    Leak(
                        state,
                        f"{probe.endpoint} {private_id}",
                        "PRIVATE id answers differently from an unknown id",
                    )
                    for private_id in fixtures.private_ids
                    if private_id in answers and answers[private_id] != missing
                ]
    return leaks


def comparable(content: bytes, *, ignore: Sequence[str], masks: Sequence[str]) -> bytes:
    """An answer as the differential check compares it, without what varies by design."""
    if ignore:
        data = json.loads(content)
        for key in ignore:
            data.pop(key, None)
        # Unescaped, or a mask with Vietnamese letters would never match.
        content = json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    for pattern in masks:
        content = re.sub(pattern.encode(), b"<masked>", content)
    return content


def snapshot_public(
    probes: Iterable[Probe], fixtures: Fixtures, owner: Client, *, state: str = "public"
) -> dict[str, tuple[int, bytes]]:
    """PUBLIC responses (logged in) keyed by request, PRIVATE-id requests included."""
    snapshot = {}
    for probe in probes:
        for request in all_requests(probe, fixtures):
            response = send(set_state(state, owner), probe, request)
            content = comparable(
                response.content,
                ignore=probe.differential_ignore,
                masks=probe.differential_masks,
            )
            key = f"{probe.endpoint[0]} {request.path} {request.body}"
            snapshot[key] = (response.status_code, content)
    return snapshot


def positive_control(probes: Iterable[Probe], fixtures: Fixtures, owner: Client) -> list[str]:
    """With the PIN every data endpoint must show PRIVATE data at its address in the NSFW
    section (a page: at its own), or the scan proves nothing. Returns the endpoints that
    showed none (stops at the first hit). Reader and the assistant never do: their probes
    carry a `marker` instead (`marker_control`)."""
    unlock(owner)
    secrets = _secrets(fixtures)
    blind = []
    for probe in probes:
        if not probe.returns_data:
            continue
        texts = (
            _scanned(probe, request, send(owner, probe, in_section(request)))
            for request in all_requests(probe, fixtures)
        )
        if not any(secret.encode() in text for text in texts for secret in secrets):
            blind.append(" ".join(probe.endpoint))
    return blind


def marker_control(
    probe: Probe, fixtures: Fixtures, client: Client, *, section: bool = False
) -> tuple[list[tuple[int, bytes]], list[str]]:
    """For a probe with a `marker`, in the client's current mode: its answers as the
    differential check compares them, and what is wrong with them (a secret in one of them,
    or the marker in none)."""
    secrets, compared, texts = _secrets(fixtures), [], []
    for request in all_requests(probe, fixtures):
        request = in_section(request) if section else request
        response = send(client, probe, request)
        texts.append(_scanned(probe, request, response))
        content = comparable(
            response.content, ignore=probe.differential_ignore, masks=probe.differential_masks
        )
        compared.append((response.status_code, content))
    problems = [f"contains {s!r}" for s in secrets if any(s.encode() in text for text in texts)]
    if not any(probe.marker.encode() in text for text in texts):
        problems.append(f"does not contain {probe.marker!r}")
    return compared, problems
