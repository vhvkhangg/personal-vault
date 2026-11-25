"""The canary scan over every endpoint (docs/privacy.md → How it is tested)."""

from __future__ import annotations

import logging

import pytest
from django.test import Client

from tests.canary.factory import CANARY, Fixtures, build_fixtures, delete_private
from tests.canary.probes import ALLOWLIST, ALLOWLIST_PREFIXES, PROBES
from tests.canary.scan import positive_control, scan_public, snapshot_public, url_patterns
from tests.helpers import make_owner_client

REAL_PROBES = [probe for probe in PROBES if not probe.leaky]
LEAKY_PROBES = [probe for probe in PROBES if probe.leaky]


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


@pytest.fixture
def fixtures() -> Fixtures:
    return build_fixtures()


def test_every_url_is_probed_or_allowlisted() -> None:
    probed = {probe.pattern for probe in PROBES}
    unaccounted = {
        pattern
        for pattern in url_patterns()
        if pattern not in probed
        and pattern not in ALLOWLIST
        and not pattern.startswith(tuple(ALLOWLIST_PREFIXES))
    }
    assert unaccounted == set(), "add a probe or an allow-list reason in canary/probes.py"
    stale = (probed | set(ALLOWLIST)) - url_patterns()
    assert stale == set(), "these probes or allow-list entries no longer match a URL"


@pytest.mark.django_db
def test_public_mode_never_shows_private_data(
    owner: Client, fixtures: Fixtures, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    leaks = scan_public(REAL_PROBES, fixtures, owner)
    assert [str(leak) for leak in leaks] == []
    # Logs may carry ids (hard rule 2; Django echoes request paths), never content.
    assert CANARY not in caplog.text


@pytest.mark.django_db
def test_public_responses_ignore_private_data(owner: Client, fixtures: Fixtures) -> None:
    # Differential check: counts, totals and pages must not change with PRIVATE rows.
    # Data endpoints only: pages embed a fresh CSRF token on every render.
    data_probes = [probe for probe in REAL_PROBES if probe.returns_data]
    with_private = snapshot_public(data_probes, fixtures, owner)
    delete_private(fixtures)
    without_private = snapshot_public(data_probes, fixtures, owner)
    changed = [path for path in with_private if with_private[path] != without_private[path]]
    assert changed == []


@pytest.mark.django_db
def test_private_mode_shows_private_data(owner: Client, fixtures: Fixtures) -> None:
    # Positive control: proves the scan looks where PRIVATE data would appear.
    assert positive_control(REAL_PROBES, fixtures, owner) == []


@pytest.mark.django_db
def test_scan_catches_a_leaky_endpoint(owner: Client, fixtures: Fixtures) -> None:
    assert LEAKY_PROBES, "the self-test needs the deliberately leaky endpoint"
    leaks = scan_public(LEAKY_PROBES, fixtures, owner)
    reasons = {leak.reason for leak in leaks}
    assert any(CANARY in reason for reason in reasons)
    assert "PRIVATE id answers differently from a random id" in reasons
