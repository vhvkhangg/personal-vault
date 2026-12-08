from __future__ import annotations

import gzip
import sqlite3
from contextlib import closing
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.selectors import list_fiction
from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, services
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET
from apps.vault import services as vault
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def live_db(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    settings.APP_PORT = 0
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return data_dir / "vault.sqlite3"


def _files(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("code", ["missing", "unreadable"])
def test_restore_refuses_missing_or_unreadable_own_tail(
    code: str, live_db: Path, drive: Path, tmp_path: Path
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("New CANARY-PRIVATE story")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    emitted = drive / "desktop-000001.age"
    if code == "missing":
        emitted.unlink()
    else:
        emitted.write_bytes(b"corrupted bundle")
    before = _files(tmp_path)

    with pytest.raises(CommandError, match=r"\b0*1\b.*--anyway"):
        call_command("restore_backup", name, "--yes", stdout=StringIO())

    assert _files(tmp_path) == before


def test_second_restore_refuses_a_missing_bundle_replayed_by_the_first(
    live_db: Path, drive: Path, tmp_path: Path
) -> None:
    make_fiction("Before the backup CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    late = make_fiction("After the backup CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 2
    adapters.database_copy.copy_to(live_db)

    assert services.restore_backup(name, now=NOW)
    with closing(sqlite3.connect(live_db)) as installed:
        assert installed.execute("SELECT sequence FROM sync_machine").fetchone() == (1,)
        assert installed.execute(
            "SELECT id FROM vault_entry WHERE id = ?", [late.pk.hex]
        ).fetchone() == (late.pk.hex,)
    (drive / "desktop-000002.age").unlink()
    before = _files(tmp_path)

    with pytest.raises(CommandError, match=r"\b000002\b.*--anyway"):
        call_command("restore_backup", name, "--yes", stdout=StringIO())

    assert _files(tmp_path) == before


def test_restore_refuses_if_drive_loses_an_own_bundle_during_catchup(
    live_db: Path, drive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("New CANARY-PRIVATE story")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    previous = live_db.read_bytes()
    before = _files(tmp_path)

    class InterruptedDrive(adapters.SyncFolder):
        checked = False

        def read(self, name: str) -> bytes:
            if name == "desktop-000001.age":
                if self.checked:
                    assert live_db.read_bytes() == previous
                    raise FileNotFoundError(name)
                self.checked = True
            return super().read(name)

    folder = InterruptedDrive(drive)
    monkeypatch.setattr(adapters, "sync_folder", lambda: folder)

    with pytest.raises(CommandError, match=r"\b000001\b.*--anyway"):
        call_command("restore_backup", name, "--yes", stdout=StringIO())

    assert _files(tmp_path) == before


def test_restore_anyway_warns_and_preserves_the_previous_database(
    live_db: Path, drive: Path
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("New CANARY-PRIVATE story")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    previous = live_db.read_bytes()
    (drive / "desktop-000001.age").unlink()
    shared = _files(drive.parent)
    warning = StringIO()

    call_command("restore_backup", name, "--yes", "--anyway", stderr=warning)

    assert "Cảnh báo" in warning.getvalue()
    assert "1" in warning.getvalue()
    assert live_db.read_bytes() != previous
    (kept,) = live_db.parent.glob("vault.sqlite3.before-restore-*")
    assert kept.read_bytes() == previous
    resumed = drive / "desktop-000002.age"
    assert resumed.is_file()
    updated = _files(drive.parent)
    updated.pop(resumed.relative_to(drive.parent))
    assert updated == shared


def _rewind_backup_migration(backup: Path, copy: Path) -> None:
    copy.write_bytes(gzip.decompress(adapters.unseal(backup.read_bytes(), SECRET)))
    with closing(sqlite3.connect(copy)) as db, db:
        db.execute("ALTER TABLE sync_machine DROP COLUMN last_backup_at")
        db.execute("ALTER TABLE sync_machine DROP COLUMN last_backup_name")
        db.execute("ALTER TABLE sync_machine DROP COLUMN backup_problem")
        db.execute("ALTER TABLE sync_machine DROP COLUMN backup_problem_at")
        db.execute("ALTER TABLE sync_receivedbundle DROP COLUMN pending_hides")
        db.executemany(
            "DELETE FROM django_migrations WHERE app = ? AND name = ?",
            [
                ("sync", "0006_backup_fields"),
                ("sync", "0007_restore_through"),
                ("sync", "0008_remove_restore_through"),
            ],
        )
    backup.write_bytes(adapters.seal(gzip.compress(copy.read_bytes()), SECRET))


@pytest.mark.parametrize("older_schema", [False, True])
def test_restore_keeps_a_later_hide_out_of_public_view_before_start(
    older_schema: bool, live_db: Path, drive: Path, tmp_path: Path
) -> None:
    story = make_fiction("Public at backup CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    if older_schema:
        _rewind_backup_migration(drive.parent / "PV-Backup" / name, tmp_path / "prior.sqlite3")
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    adapters.database_copy.copy_to(live_db)
    shared = _files(drive.parent)

    call_command("restore_backup", name, "--yes", stdout=StringIO())

    with closing(sqlite3.connect(live_db)) as installed:
        assert installed.execute(
            "SELECT nsfw FROM vault_entry WHERE id = ?", [story.pk.hex]
        ).fetchone() == (1,)
        installed.backup(connection.connection)
    assert list_fiction(mode=PrivacyMode.PRIVATE).filter(pk=story.pk).exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert _files(drive.parent) == shared
