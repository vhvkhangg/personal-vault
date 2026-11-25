"""The canary scan (docs/privacy.md → How it is tested).

Calls every probe in PUBLIC mode under several session states and reports any response
whose body or headers contain the canary or a PRIVATE id, or where a PRIVATE detail
answers differently from a random id.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import timedelta

from django.http import HttpResponseBase
from django.test import Client
from django.urls import URLResolver, get_resolver

from apps.users import selectors as user_selectors
from apps.users import services as user_services
from tests.canary.factory import CANARY, Fixtures
from tests.canary.probes import ID, Probe
from tests.helpers import unlock

SESSION_STATES = ("anonymous", "garbage", "expired", "public")


def url_patterns() -> set[str]:
    def walk(patterns: Iterable[object], prefix: str) -> Iterator[str]:
        for pattern in patterns:
            if isinstance(pattern, URLResolver):
                yield from walk(pattern.url_patterns, prefix + str(pattern.pattern))
            else:
                yield prefix + str(pattern.pattern)  # type: ignore[attr-defined]

    return set(walk(get_resolver().url_patterns, ""))


def client_in(state: str, owner: Client) -> Client:
    """A client in one of the PUBLIC-mode session states."""
    if state == "anonymous":
        return Client()
    session = owner.session
    if state == "garbage":
        session[user_selectors.UNLOCKED_AT_KEY] = "not a time"
        session[user_selectors.LAST_ACTION_KEY] = ["garbage"]
    elif state == "expired":
        long_ago = (user_services.clock.now() - timedelta(minutes=11)).isoformat()
        session[user_selectors.UNLOCKED_AT_KEY] = long_ago
        session[user_selectors.LAST_ACTION_KEY] = long_ago
    else:
        session.pop(user_selectors.UNLOCKED_AT_KEY, None)
        session.pop(user_selectors.LAST_ACTION_KEY, None)
    session.save()
    return owner


def paths(probe: Probe, fixtures: Fixtures) -> list[str]:
    if ID not in probe.path:
        return [probe.path]
    ids = [*fixtures.private_ids, *fixtures.public_ids, fixtures.missing_id]
    return [probe.path.replace(ID, str(entry_id)) for entry_id in ids]


def _text(response: HttpResponseBase) -> str:
    headers = "\n".join(f"{name}: {value}" for name, value in response.items())
    body = b"".join(response.streaming_content) if response.streaming else response.content  # type: ignore[attr-defined]
    return headers + "\n" + body.decode(errors="replace")


@dataclass
class Leak:
    state: str
    path: str
    reason: str

    def __str__(self) -> str:
        return f"[{self.state}] GET {self.path}: {self.reason}"


def _secrets(fixtures: Fixtures) -> list[str]:
    ids = fixtures.private_ids
    return [CANARY, *(str(i) for i in ids), *(i.hex for i in ids)]


def scan_public(probes: Iterable[Probe], fixtures: Fixtures, owner: Client) -> list[Leak]:
    leaks: list[Leak] = []
    secrets = _secrets(fixtures)
    for state in SESSION_STATES:
        client = client_in(state, owner)
        for probe in probes:
            for path in paths(probe, fixtures):
                text = _text(client.get(path))
                leaks += [Leak(state, path, f"contains {s!r}") for s in secrets if s in text]
            if ID in probe.path:
                leaks += _hidden_equals_missing(state, client, probe, fixtures)
    return leaks


def _hidden_equals_missing(
    state: str, client: Client, probe: Probe, fixtures: Fixtures
) -> list[Leak]:
    missing = client.get(probe.path.replace(ID, str(fixtures.missing_id)))
    leaks = []
    for private_id in fixtures.private_ids:
        path = probe.path.replace(ID, str(private_id))
        hidden = client.get(path)
        if (hidden.status_code, hidden.content) != (missing.status_code, missing.content):
            leaks.append(Leak(state, path, "PRIVATE id answers differently from a random id"))
    return leaks


def snapshot_public(
    probes: Iterable[Probe], fixtures: Fixtures, owner: Client
) -> dict[str, tuple[int, bytes]]:
    """PUBLIC responses (logged in) keyed by path, PRIVATE-id paths included."""
    client = client_in("public", owner)
    return {
        path: (response.status_code, response.content)
        for probe in probes
        for path in paths(probe, fixtures)
        for response in [client.get(path)]
    }


def positive_control(probes: Iterable[Probe], fixtures: Fixtures, owner: Client) -> list[str]:
    """In PRIVATE mode every data endpoint must show PRIVATE data, or the scan proves
    nothing. Returns the probes that showed none."""
    unlock(owner)
    secrets = _secrets(fixtures)
    blind = []
    for probe in probes:
        if not probe.returns_data:
            continue
        texts = [_text(owner.get(path)) for path in paths(probe, fixtures)]
        if not any(secret in text for secret in secrets for text in texts):
            blind.append(probe.pattern)
    return blind
