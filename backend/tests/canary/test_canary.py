"""The canary scan over every endpoint (docs/privacy.md → How it is tested).

The scan runs as one test per probe, each on freshly built fixtures, so the gate can
spread the probes over several processes (pytest-xdist)."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.http import HttpResponse
from django.test import Client

from apps.feed import adapters as feed_adapters
from apps.media.models import Media
from apps.media.tests.factories import configure_drive
from apps.portability.exporters import EXPORTERS
from apps.users import selectors as user_selectors
from apps.users import services as user_services
from apps.vault.models import Entry
from apps.vault.selectors import PRIVATE_EXACT_MESSAGE
from shared.privacy import PrivacyMode
from shared.text import normalize_name
from tests.canary.factory import CANARY, Fixtures, build_fixtures, delete_private
from tests.canary.probes import (
    ALLOWLIST,
    ALLOWLIST_PREFIXES,
    PRIVATE_IMAGE_DUPLICATE,
    PROBES,
    Probe,
)
from tests.canary.scan import (
    WRITE_LEAK,
    all_requests,
    endpoints,
    positive_control,
    scan_public,
    send,
    set_state,
    snapshot_public,
)
from tests.helpers import make_owner_client, unlock

REAL_PROBES = [probe for probe in PROBES if not probe.leaky]
LEAKY_PROBES = [probe for probe in PROBES if probe.leaky]
# Data endpoints only in the differential check: pages embed a fresh CSRF token on every
# render.
DATA_PROBES = [probe for probe in REAL_PROBES if probe.returns_data or probe.differential]
WRITE_PROBES = [probe for probe in REAL_PROBES if probe.mutates]
CONTROL_PROBES = [probe for probe in REAL_PROBES if probe.returns_data]
# Writes that really delete PRIVATE rows in PRIVATE mode (then rolled back).
PURGES = {("DELETE", "/api/trash/{entry_id}"), ("POST", "/api/trash/empty")}


def probe_name(probe: Probe) -> str:
    """The test id: method and path as requested (several probes share an endpoint)."""
    return f"{probe.endpoint[0]} {probe.path}"


def each(probes: list[Probe]) -> pytest.MarkDecorator:
    return pytest.mark.parametrize("probe", probes, ids=probe_name)


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Client:
    # Pretend the app started an hour ago, so the "expired" state is a real idle
    # timeout and not the app-restart rule.
    started = user_services.clock.now() - timedelta(hours=1)
    monkeypatch.setattr(user_selectors, "PROCESS_STARTED_AT", started)
    return make_owner_client()


@pytest.fixture
def fixtures(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fixtures:
    configure_drive(settings, tmp_path, monkeypatch)
    built = build_fixtures()
    monkeypatch.setattr(feed_adapters, "feed_fetcher", lambda: built.feed_fetcher)
    return built


def test_every_endpoint_is_probed_or_allowlisted() -> None:
    known = endpoints()
    probed = {probe.endpoint for probe in PROBES}
    unaccounted = {
        endpoint
        for endpoint in known
        if endpoint not in probed
        and endpoint not in ALLOWLIST
        and not endpoint[1].startswith(tuple(ALLOWLIST_PREFIXES))
    }
    assert unaccounted == set(), "add a probe or an allow-list reason in canary/probes.py"
    stale = (probed | set(ALLOWLIST)) - known
    assert stale == set(), "these probes or allow-list entries no longer match an endpoint"


def test_every_export_has_public_and_private_probes() -> None:
    modules = {exporter.module for exporter in EXPORTERS.all()}
    downloads = [
        probe for probe in REAL_PROBES if probe.endpoint == ("GET", "/api/export/{module}")
    ]
    assert {probe.path for probe in downloads if probe.differential} == {
        f"/api/export/{module}" for module in modules | {"nothing"}
    }
    assert {probe.path for probe in downloads if probe.returns_data} == {
        f"/api/export/{module}?include_private=true" for module in modules
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("module", "query"), [("fiction", "synthetic story"), ("film", "synthetic film")]
)
def test_import_preview_and_template_are_private_admin_tools(
    owner: Client,
    fixtures: Fixtures,
    module: str,
    query: str,
) -> None:
    path = f"/admin/import/{module}/"
    page = Probe(endpoint=("GET", path), path=path, returns_data=False)
    template = Probe(
        endpoint=("GET", f"{path}template.csv"),
        path=f"{path}template.csv",
        returns_data=False,
    )
    # The file has no canary. Any canary in the PRIVATE response comes from dedup.
    preview = Probe(
        endpoint=("POST", path),
        path=path,
        returns_data=True,
        body='{"action":"preview"}',
        multipart_files=(("file", "probe.json", json.dumps([{"Tên": query}]).encode()),),
    )
    probes = [page, template, preview]
    assert scan_public(probes, fixtures, owner) == []
    assert positive_control(probes, fixtures, owner) == []
    with_private = snapshot_public(probes, fixtures, owner)
    delete_private(fixtures)
    assert snapshot_public(probes, fixtures, owner) == with_private


@pytest.mark.django_db
@pytest.mark.parametrize("module", ["fiction", "film"])
def test_import_trash_match_contains_no_private_data_in_public_mode(
    owner: Client,
    fixtures: Fixtures,
    module: str,
) -> None:
    entry = Entry.objects.get(
        kind=f"{module}.{module}",
        deleted_at__isnull=False,
        pk__in=fixtures.private_ids,
    )
    path = f"/admin/import/{module}/trash/{entry.pk}/"
    for state in ("public", "expired", "garbage", "restart", "anonymous"):
        response = set_state(state, owner).get(path)
        assert response.status_code == 302
        # The PIN or login redirect may repeat the UUID already in the request.
        assert CANARY not in response["Location"]
        assert CANARY.encode() not in response.content
    unlock(owner)
    visible = owner.get(path)
    assert visible.status_code == 200
    assert CANARY.encode() in visible.content
    assert "no-store" in visible["Cache-Control"]
    before = set_state("public", owner).get(path)
    delete_private(fixtures)
    after = set_state("public", owner).get(path)
    assert (after.status_code, after["Location"], after.content) == (
        before.status_code,
        before["Location"],
        before.content,
    )


@pytest.mark.django_db
@each(REAL_PROBES)
def test_public_mode_never_shows_private_data(
    probe: Probe, owner: Client, fixtures: Fixtures, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    leaks = scan_public([probe], fixtures, owner)
    assert [str(leak) for leak in leaks] == []
    # Logs may carry ids (hard rule 2; Django echoes request paths), never content.
    assert CANARY not in caplog.text
    assert normalize_name(CANARY) not in caplog.text


@pytest.mark.django_db
@each(DATA_PROBES)
def test_public_responses_ignore_private_data(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    # Differential check: counts, totals and pages must not change with PRIVATE rows.
    with_private = snapshot_public([probe], fixtures, owner)
    delete_private(fixtures)
    without_private = snapshot_public([probe], fixtures, owner)
    changed = [path for path in with_private if with_private[path] != without_private[path]]
    assert changed == []


@pytest.mark.django_db
def test_public_upload_of_a_hidden_duplicate_reports_only_the_fixed_error(
    owner: Client, fixtures: Fixtures
) -> None:
    probe = PRIVATE_IMAGE_DUPLICATE
    [request] = all_requests(probe, fixtures)
    with_private = send(owner, probe, request)
    assert (with_private.status_code, with_private.json()) == (
        400,
        {"detail": PRIVATE_EXACT_MESSAGE, "file": "probe.png"},
    )
    delete_private(fixtures)
    without_private = send(owner, probe, request)
    assert without_private.status_code == 201
    [image] = without_private.json()
    assert image["is_private"] is False


def test_the_purges_are_write_probes() -> None:
    assert {probe.endpoint for probe in WRITE_PROBES} >= PURGES


@pytest.mark.django_db
@each(WRITE_PROBES)
def test_write_probes_leave_the_fixtures_as_they_were(
    probe: Probe, owner: Client, fixtures: Fixtures
) -> None:
    def state() -> list[tuple[object, ...]]:
        return list(Entry.objects.order_by("pk").values_list("pk", "deleted_at", "rev"))

    before = state()
    scan_public([probe], fixtures, owner, states=("public",))  # the main scan does all states
    unlock(owner)  # PRIVATE mode: purge and empty really delete PRIVATE rows here
    statuses = {
        send(owner, probe, request).status_code for request in all_requests(probe, fixtures)
    }
    if probe.endpoint in PURGES:
        # Purge and empty really ran (and were rolled back), not only answered "not found".
        assert 204 in statuses
    assert state() == before


def test_every_write_probe_is_marked_as_one() -> None:
    # An unmarked write would keep its changes for the probe's later requests and skip the
    # PRIVATE-row check. Dedup, search and the quick check are POST only to keep words out
    # of URLs: they read.
    reads_by_post = {
        ("POST", "/api/dedup"),
        ("POST", "/api/search"),
        ("POST", "/api/search/module"),
        ("POST", "/api/accounts/check"),  # the quick check reads too
    }
    unmarked = [
        probe.endpoint
        for probe in PROBES
        if probe.endpoint[0] != "GET" and probe.endpoint not in reads_by_post and not probe.mutates
    ]
    assert unmarked == []


@pytest.mark.django_db
@each(CONTROL_PROBES)
def test_private_mode_shows_private_data(
    probe: Probe, owner: Client, fixtures: Fixtures, caplog: pytest.LogCaptureFixture
) -> None:
    # Positive control: proves the scan looks where PRIVATE data would appear.
    caplog.set_level(logging.DEBUG)
    assert positive_control([probe], fixtures, owner) == []
    # Logs carry ids only, in PRIVATE mode too (hard rule 2).
    assert CANARY not in caplog.text
    assert normalize_name(CANARY) not in caplog.text


@pytest.mark.django_db
def test_scan_catches_a_leaky_endpoint(owner: Client, fixtures: Fixtures) -> None:
    assert LEAKY_PROBES, "the self-test needs the deliberately leaky endpoint"
    leaks = scan_public(LEAKY_PROBES, fixtures, owner, states=("public",))
    reasons = {leak.reason for leak in leaks}
    assert any(CANARY in reason for reason in reasons)
    # The route hidden from the schema was really requested, not only listed.
    assert any(leak.request.startswith("GET /api/canary-leaky/hidden/") for leak in leaks)
    assert "PRIVATE id answers differently from an unknown id" in reasons
    # A write that damages PRIVATE rows is caught although its answer is a bare 204.
    assert any(leak.reason == WRITE_LEAK and "empty-trash" in leak.request for leak in leaks)
    # A sync change naming a PRIVATE record, with no row changed (docs/modules/sync.md).
    assert any(leak.reason == WRITE_LEAK and "record-change" in leak.request for leak in leaks)


def test_routes_hidden_from_the_schema_are_still_listed() -> None:
    assert ("GET", "/api/canary-leaky/hidden/{note_id}") in endpoints()


@pytest.mark.django_db
def test_differential_check_catches_a_leaky_count(owner: Client, fixtures: Fixtures) -> None:
    with_private = snapshot_public(LEAKY_PROBES, fixtures, owner)
    delete_private(fixtures)
    without_private = snapshot_public(LEAKY_PROBES, fixtures, owner)
    count_request = "GET /api/canary-leaky/count None"
    assert with_private[count_request] != without_private[count_request]


@pytest.mark.django_db
def test_scan_finds_private_text_in_every_form(owner: Client, fixtures: Fixtures) -> None:
    # The normalised canary (how names and search documents store it) and a PRIVATE alias
    # without the canary, escaped as \\uXXXX in JSON, both count as leaks.
    from tests.canary.scan import _secrets, _text

    secrets = _secrets(fixtures)
    assert "canary private" in secrets
    alias = next(name for name in fixtures.private_names if CANARY not in name)
    escaped = HttpResponse(json.dumps({"name": alias}), content_type="application/json")
    assert alias in secrets
    assert alias.encode() in _text(escaped)


@pytest.mark.django_db
def test_only_a_purge_cascade_may_touch_private_link_rows(fixtures: Fixtures) -> None:
    # The one allowed PUBLIC-mode change to PRIVATE rows (docs/privacy.md → Writes in
    # PUBLIC mode): links deleted because their PUBLIC end was purged. Nothing else.
    from apps.people.models import Relationship
    from apps.vault.services import purge_entry
    from tests.canary.scan import _damaged, _private_rows, _purgeable

    trashed = Entry.objects.filter(pk__in=fixtures.public_ids, deleted_at__isnull=False)
    person = next(e for e in trashed if e.kind == "people.person")
    before, purgeable = _private_rows(fixtures), _purgeable()
    purge_entry(person.pk, mode=PrivacyMode.PUBLIC)
    assert _damaged(before, _private_rows(fixtures), purgeable=purgeable) is False
    # Not in the trash before the write: a hard delete of a live entry is caught.
    assert _damaged(before, _private_rows(fixtures), purgeable=set()) is True
    before, purgeable = _private_rows(fixtures), _purgeable()
    Relationship.objects.filter(pk__in=fixtures.private_ids).first().delete()  # type: ignore[union-attr]
    assert _damaged(before, _private_rows(fixtures), purgeable=purgeable) is True


@pytest.mark.django_db
def test_public_trash_hides_its_images_and_purge_can_remove_them(
    owner: Client, fixtures: Fixtures
) -> None:
    from tests.canary.scan import _damaged, _private_rows, _purgeable

    images = list(
        Media.objects.filter(entry_id__in=fixtures.public_ids, entry__deleted_at__isnull=False)
    )
    assert sorted(image.is_private for image in images) == [False, True]
    entry_id = images[0].entry_id
    assert all(image.entry_id == entry_id for image in images)
    for suffix in ("file", "small"):
        missing = owner.get(f"/api/media/{fixtures.missing_id}/{suffix}")
        for image in images:
            response = owner.get(f"/api/media/{image.pk}/{suffix}")
            assert (response.status_code, response.content) == (404, missing.content)

    before, purgeable = _private_rows(fixtures), _purgeable()
    assert owner.delete(f"/api/trash/{entry_id}").status_code == 204
    assert not Media.objects.filter(entry_id=entry_id).exists()
    assert _damaged(before, _private_rows(fixtures), purgeable=purgeable) is False
