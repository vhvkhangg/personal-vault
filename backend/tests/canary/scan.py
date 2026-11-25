"""The canary scan (docs/privacy.md → How it is tested).

Calls every probe in PUBLIC mode under several session states and reports any response
whose headers, cookies or body contain the canary or a PRIVATE id, or where a PRIVATE
detail answers differently from an id that matches nothing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.http import HttpResponseBase
from django.test import Client
from django.urls import URLResolver, get_resolver

from apps.users import selectors as user_selectors
from apps.users import services as user_services
from apps.vault.models import Entry, EntryName, EntryTag, Tag, TagGroup
from config.api import api
from tests.canary.factory import CANARY, Fixtures
from tests.canary.probes import ID, NAME, Probe
from tests.canary.testapp.models import CanaryLine, CanaryNote
from tests.helpers import unlock

SESSION_STATES = ("anonymous", "garbage", "expired", "public")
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
    resolver (as GET)."""
    schema_paths = api.get_openapi_schema()["paths"]
    operations = {(method.upper(), path) for path, item in schema_paths.items() for method in item}
    pages = set()
    for pattern in url_patterns():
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
    """Put the owner's session into one PUBLIC-mode state (before every request: the
    middleware clears stale keys after the first one)."""
    if state == "anonymous":
        return Client()
    session = owner.session
    if state == "garbage":
        session[user_selectors.UNLOCKED_AT_KEY] = "not a time"
        session[user_selectors.LAST_ACTION_KEY] = ["garbage"]
    elif state == "expired":  # unlocked in this process, idle for 11 minutes
        idle = (user_services.clock.now() - timedelta(minutes=11)).isoformat()
        session[user_selectors.UNLOCKED_AT_KEY] = idle
        session[user_selectors.LAST_ACTION_KEY] = idle
    else:
        session.pop(user_selectors.UNLOCKED_AT_KEY, None)
        session.pop(user_selectors.LAST_ACTION_KEY, None)
    session.save()
    return owner


def requests(probe: Probe, fixtures: Fixtures) -> list[tuple[str, str | None]]:
    """(path, body) pairs: one per id for detail paths, one per PRIVATE name for bodies."""
    ids = [*fixtures.private_ids, *fixtures.public_ids, fixtures.missing_id]
    paths = [probe.path.replace(ID, str(i)) for i in ids] if ID in probe.path else [probe.path]
    if probe.body is None or NAME not in probe.body:
        return [(path, probe.body) for path in paths]
    return [
        # json.dumps escapes quotes and backslashes, so the body stays valid JSON.
        (path, probe.body.replace(NAME, json.dumps(name)[1:-1]))
        for path in paths
        for name in fixtures.private_names
    ]


def send(client: Client, probe: Probe, path: str, body: str | None) -> Any:  # test response
    if not probe.mutates:
        return _request(client, probe, path, body)
    with transaction.atomic():  # a savepoint inside the test's transaction
        response = _request(client, probe, path, body)
        transaction.set_rollback(True)
    return response


def _private_rows(fixtures: Fixtures) -> list[list[Any]]:
    """Every column of the PRIVATE fixture rows a write could change, found by owner so a
    row added to a PRIVATE entry or group shows up too: entries and their module rows,
    names, tag links, child lines, and the PRIVATE-only groups and their tags."""
    ids = fixtures.private_ids
    entries = Entry.objects.filter(pk__in=ids).values("pk")
    groups = TagGroup.objects.filter(pk__in=ids).values("pk")
    return [
        list(rows.order_by("pk").values())
        for rows in (
            Entry.objects.filter(pk__in=entries),
            CanaryNote.objects.filter(pk__in=entries),
            EntryName.objects.filter(entry__in=entries),
            EntryTag.objects.filter(entry__in=entries),
            CanaryLine.objects.filter(entry__in=entries),
            TagGroup.objects.filter(pk__in=groups),
            Tag.objects.filter(group__in=groups),
        )
    ]


def _send_watching(
    client: Client, probe: Probe, path: str, body: str | None, fixtures: Fixtures
) -> tuple[Any, bool]:
    """Like `send`, and for a write also whether it changed any PRIVATE row: a PUBLIC-mode
    write must leave PRIVATE data alone, and the rollback would otherwise hide it."""
    if not probe.mutates:
        return _request(client, probe, path, body), False
    with transaction.atomic():
        before = _private_rows(fixtures)
        response = _request(client, probe, path, body)
        changed = _private_rows(fixtures) != before
        transaction.set_rollback(True)
    return response, changed


def _request(client: Client, probe: Probe, path: str, body: str | None) -> Any:
    method = probe.endpoint[0].lower()
    if method == "get":
        return client.get(path)
    return getattr(client, method)(path, data=body or "{}", content_type="application/json")


def _text(response: HttpResponseBase) -> str:
    headers = "\n".join(f"{name}: {value}" for name, value in response.items())
    cookies = response.cookies.output()
    body = b"".join(response.streaming_content) if response.streaming else response.content  # type: ignore[attr-defined]
    return f"{headers}\n{cookies}\n{body.decode(errors='replace')}"


@dataclass
class Leak:
    state: str
    request: str
    reason: str

    def __str__(self) -> str:
        return f"[{self.state}] {self.request}: {self.reason}"


def _secrets(fixtures: Fixtures) -> list[str]:
    ids = fixtures.private_ids
    return [CANARY, *(str(i) for i in ids), *(i.hex for i in ids)]


def scan_public(probes: Iterable[Probe], fixtures: Fixtures, owner: Client) -> list[Leak]:
    leaks: list[Leak] = []
    secrets = _secrets(fixtures)
    for state in SESSION_STATES:
        for probe in probes:
            answers = {}
            for path, body in requests(probe, fixtures):
                client = set_state(state, owner)
                response, damaged = _send_watching(client, probe, path, body, fixtures)
                answers[path] = (response.status_code, response.content)
                label = f"{probe.endpoint[0]} {path}"
                text = _text(response)
                leaks += [Leak(state, label, f"contains {s!r}") for s in secrets if s in text]
                if damaged:
                    leaks.append(Leak(state, label, WRITE_LEAK))
            if ID in probe.path:
                missing = answers[probe.path.replace(ID, str(fixtures.missing_id))]
                leaks += [
                    Leak(state, path, "PRIVATE id answers differently from an unknown id")
                    for private_id in fixtures.private_ids
                    for path in [probe.path.replace(ID, str(private_id))]
                    if answers[path] != missing
                ]
    return leaks


def snapshot_public(
    probes: Iterable[Probe], fixtures: Fixtures, owner: Client
) -> dict[str, tuple[int, bytes]]:
    """PUBLIC responses (logged in) keyed by request, PRIVATE-id paths included."""
    snapshot = {}
    for probe in probes:
        for path, body in requests(probe, fixtures):
            response = send(set_state("public", owner), probe, path, body)
            content = response.content
            if probe.differential_ignore:
                data = json.loads(content)
                for key in probe.differential_ignore:
                    data.pop(key, None)
                content = json.dumps(data, sort_keys=True).encode()
            snapshot[f"{probe.endpoint[0]} {path} {body}"] = (response.status_code, content)
    return snapshot


def positive_control(probes: Iterable[Probe], fixtures: Fixtures, owner: Client) -> list[str]:
    """In PRIVATE mode every data endpoint must show PRIVATE data, or the scan proves
    nothing. Returns the endpoints that showed none."""
    unlock(owner)
    secrets = _secrets(fixtures)
    blind = []
    for probe in probes:
        if not probe.returns_data:
            continue
        texts = [_text(send(owner, probe, path, body)) for path, body in requests(probe, fixtures)]
        if not any(secret in text for secret in secrets for text in texts):
            blind.append(" ".join(probe.endpoint))
    return blind
