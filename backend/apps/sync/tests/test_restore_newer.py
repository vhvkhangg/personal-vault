"""Refusing a restore when an own bundle (in PV-Sync or waiting in the old database) was made
by a newer app: newer migration or newer format version (docs/modules/sync.md → Slice 6)."""

from __future__ import annotations

import gzip
import html
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, services
from apps.sync.models import OutgoingBundle, ProblemKind, SyncProblem
from apps.sync.services.restore_job import JobState, RestoreJob
from apps.sync.tests.damage import save_test_db
from apps.sync.tests.fakes import FakeKeys, wait_until
from apps.sync.tests.laptop import LAPTOP_ID, NOW, SECRET
from shared.sync_folder import write_sync_folder

pytestmark = pytest.mark.django_db(transaction=True)

NEWER_OWN_MESSAGE = "Có gói đồng bộ do phiên bản app mới hơn tạo; hãy cập nhật app trước."
PAGE = "/khoi-phuc/"
START = f"{PAGE}start/"


def _sealed(payload: dict[str, Any]) -> bytes:
    return adapters.seal(gzip.compress(json.dumps(payload).encode("utf-8")), SECRET)


def _newer_bundle_bytes(machine: str, sequence: int, *, cause: str) -> bytes:
    if cause == "newer format":
        # A future format version may even have a different shape; version check must come first.
        return _sealed({"format": bundle.FORMAT, "version": bundle.VERSION + 1})
    if cause == "newer migration":
        payload = {
            "format": bundle.FORMAT,
            "version": bundle.VERSION,
            "machine": machine,
            "sequence": sequence,
            "created_at": NOW.isoformat(),
            "schema": {**bundle.local_schema(), "vault": "9999_from_the_future"},
            "changes": [],
            "gives_up": None,
            "asks": {},
        }
        return _sealed(payload)
    raise AssertionError(cause)


def _snapshot_tree(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_read_bundle_treats_higher_integer_version_as_newer_schema() -> None:
    # Our format with version > VERSION raises NewerSchema before shape is checked.
    with pytest.raises(bundle.NewerSchema):
        bundle.read_bundle(
            _sealed({"format": "pv-sync", "version": bundle.VERSION + 1}), secret=SECRET
        )
    with pytest.raises(bundle.NewerSchema):
        bundle.read_bundle(_sealed({"format": "pv-sync", "version": 99}), secret=SECRET)

    # Lower version, bool/string version, or another format stays UnknownBundleFormat.
    for payload in (
        {"format": "other", "version": 99},
        {"format": "pv-sync", "version": 1},
        {"format": "pv-sync", "version": 2},
        {"format": "pv-sync", "version": True},
        {"format": "pv-sync", "version": "4"},
        {"format": "pv-sync", "version": 4.0},
    ):
        with pytest.raises(bundle.UnknownBundleFormat):
            bundle.read_bundle(_sealed(payload), secret=SECRET)


@pytest.mark.parametrize("cause", ["newer migration", "newer format"])
def test_ordinary_pull_reports_newer_app_for_both_causes(
    keys: FakeKeys, drive: Path, cause: str
) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    drive.mkdir(parents=True, exist_ok=True)
    (drive / bundle.machine_file_name("laptop")).write_bytes(
        bundle.make_machine_file(machine="laptop", machine_id=LAPTOP_ID, secret=SECRET)
    )
    (drive / bundle.bundle_file_name("laptop", 1)).write_bytes(
        _newer_bundle_bytes("laptop", 1, cause=cause)
    )

    assert services.pull(now=NOW) == 0
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.NEWER_APP, 1)


@pytest.fixture
def restore_job(monkeypatch: pytest.MonkeyPatch) -> Iterator[RestoreJob]:
    job = RestoreJob()
    monkeypatch.setattr(services, "current_restore", job)
    yield job
    wait_until(lambda: job.current().state is not JobState.PREPARING)
    job.decline(job.current().id)


@pytest.fixture
def setup_for_restore(keys: FakeKeys, google: Path, settings: Settings) -> tuple[Path, Path, str]:
    data = Path(settings.DATA_DIR)
    (data / "app.lock").touch()
    google.mkdir()
    write_sync_folder(data, google)
    keys.set(SECRET)
    services.set_machine_name("desktop")
    make_fiction("Truyện trước bản sao lưu CANARY-PRIVATE")
    backup = services.backup_now(now=NOW)
    return data, google / adapters.FOLDER_NAME, backup


@pytest.mark.parametrize("position", ["alone", "before readable", "behind lost"])
@pytest.mark.parametrize("cause", ["newer migration", "newer format"])
def test_restore_refuses_newer_own_bundle_in_pv_sync_everywhere(
    setup_for_restore: tuple[Path, Path, str],
    restore_server: None,
    restore_job: RestoreJob,
    position: str,
    cause: str,
) -> None:
    data, pv_sync, backup = setup_for_restore
    make_fiction("Gói 1")
    assert services.sync_now(now=NOW + timedelta(minutes=1)).sent == 1
    if position in ("before readable", "behind lost"):
        make_fiction("Gói 2")
        assert services.sync_now(now=NOW + timedelta(minutes=2)).sent == 2
    save_test_db(data / "vault.sqlite3")

    if position in ("alone", "before readable"):
        (pv_sync / bundle.bundle_file_name("desktop", 1)).write_bytes(
            _newer_bundle_bytes("desktop", 1, cause=cause)
        )
    else:  # behind lost
        (pv_sync / bundle.bundle_file_name("desktop", 1)).unlink()
        (pv_sync / bundle.bundle_file_name("desktop", 2)).write_bytes(
            _newer_bundle_bytes("desktop", 2, cause=cause)
        )

    before_db = (data / "vault.sqlite3").read_bytes()
    before_sync = _snapshot_tree(pv_sync)

    # Command without --give-up refuses with the exact message and does NOT hint --give-up.
    with pytest.raises(CommandError) as exc:
        call_command("restore_backup", backup, "--yes", stdout=StringIO())
    assert str(exc.value) == NEWER_OWN_MESSAGE
    assert "--give-up" not in str(exc.value)

    # Command with --give-up ALSO refuses and changes nothing.
    with pytest.raises(CommandError) as exc_give_up:
        call_command("restore_backup", backup, "--yes", "--give-up", stdout=StringIO())
    assert str(exc_give_up.value) == NEWER_OWN_MESSAGE

    # Restore page refuses, never offers give-up, and leaves DB and PV-Sync untouched.
    client = Client()
    client.post(START, {"name": backup})
    wait_until(lambda: restore_job.current().state is not JobState.PREPARING)
    assert restore_job.current().state is JobState.FAILED
    assert restore_job.current().missing == ()
    page = html.unescape(client.get(PAGE).content.decode())
    assert NEWER_OWN_MESSAGE in page
    assert 'name="give_up"' not in page

    assert (data / "vault.sqlite3").read_bytes() == before_db
    assert _snapshot_tree(pv_sync) == before_sync


@pytest.mark.parametrize("cause", ["newer migration", "newer format"])
def test_restore_refuses_newer_waiting_bundle_in_old_database_everywhere(
    setup_for_restore: tuple[Path, Path, str],
    restore_server: None,
    restore_job: RestoreJob,
    cause: str,
) -> None:
    data, pv_sync, backup = setup_for_restore
    live = data / "vault.sqlite3"
    # Save a live DB holding an undelivered OutgoingBundle(sequence=1) made by a newer app.
    newer_bytes = _newer_bundle_bytes("desktop", 1, cause=cause)
    OutgoingBundle.objects.create(sequence=1, data=newer_bytes, created_at=NOW)
    save_test_db(live)
    with closing(sqlite3.connect(live)) as db:
        db.execute("UPDATE sync_machine SET sequence = 1")
        db.commit()
    OutgoingBundle.objects.all().delete()

    before_db = live.read_bytes()
    before_sync = _snapshot_tree(pv_sync)
    assert not (pv_sync / bundle.bundle_file_name("desktop", 1)).exists()

    with pytest.raises(CommandError) as exc:
        call_command("restore_backup", backup, "--yes", stdout=StringIO())
    assert str(exc.value) == NEWER_OWN_MESSAGE
    assert "--give-up" not in str(exc.value)

    with pytest.raises(CommandError) as exc_give_up:
        call_command("restore_backup", backup, "--yes", "--give-up", stdout=StringIO())
    assert str(exc_give_up.value) == NEWER_OWN_MESSAGE

    client = Client()
    client.post(START, {"name": backup})
    wait_until(lambda: restore_job.current().state is not JobState.PREPARING)
    assert restore_job.current().state is JobState.FAILED
    assert restore_job.current().missing == ()
    page = html.unescape(client.get(PAGE).content.decode())
    assert NEWER_OWN_MESSAGE in page
    assert 'name="give_up"' not in page

    assert live.read_bytes() == before_db
    assert _snapshot_tree(pv_sync) == before_sync
