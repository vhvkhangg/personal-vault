from __future__ import annotations

import gzip
import logging
import os
import sqlite3
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from uuid import uuid4

import pytest
from django.contrib import messages
from django.core.management import CommandError, call_command
from django.test import Client
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import BackupProblem, Machine
from apps.sync.tests.damage import held_without_sharing
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import SECRET
from apps.sync.timer import SyncTimer
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

NOW = datetime(2026, 12, 8, 16, 59, 58, tzinfo=UTC)
NAME = "desktop-20261208-235958.bak.age"
BUTTON = "/admin/sync/machine/backup-now/"
STATUS = "/admin/sync/machine/"

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def target(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Path:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive.parent / "PV-Backup"


def _claim_own_identity(target: Path) -> None:
    machine = Machine.objects.get()
    pv_sync = target.parent / adapters.FOLDER_NAME
    pv_sync.mkdir(parents=True, exist_ok=True)
    (pv_sync / bundle.machine_file_name(machine.name)).write_bytes(
        bundle.make_machine_file(machine=machine.name, machine_id=machine.machine_id, secret=SECRET)
    )


def test_backup_seals_a_consistent_database_and_prunes_after_verification(
    target: Path,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = make_fiction("Truyện CANARY-PRIVATE")
    _claim_own_identity(target)
    target.mkdir(parents=True)
    early = target / "desktop-20261208-000000.bak.age"
    kept_same_day = [
        target / "desktop-20261208-000001.bak.age",
        target / "desktop-20261208-000002.bak.age",
    ]
    foreign = target / "laptop-20261208-000000.bak.age"
    early.write_bytes(b"unreadable earlier backup")
    for path in kept_same_day:
        path.write_bytes(b"kept same-day backup")
    foreign.write_bytes(b"synthetic foreign backup")
    opened_names: list[str] = []

    class TrackingFolder(adapters.BackupFolder):
        def read(self, name: str) -> bytes:
            opened_names.append(name)
            return super().read(name)

    monkeypatch.setattr(
        adapters, "backup_folder", lambda machine: TrackingFolder(target, machine=machine)
    )

    assert services.backup_now(now=NOW) == NAME
    assert opened_names == [NAME]
    data = (target / NAME).read_bytes()
    assert data.startswith(b"age-encryption.org/")
    assert b"CANARY-PRIVATE" not in data
    opened = tmp_path / "opened.sqlite3"
    opened.write_bytes(gzip.decompress(adapters.unseal(data, SECRET)))
    with closing(sqlite3.connect(opened)) as db:
        assert db.execute("SELECT id FROM vault_entry").fetchall() == [(entry.pk.hex,)]
    machine = Machine.objects.get()
    assert (machine.last_backup_at, machine.last_backup_name, machine.backup_problem) == (
        NOW, NAME, "",
    )  # fmt: skip
    assert not early.exists()
    assert all(path.exists() for path in kept_same_day)
    assert foreign.read_bytes() == b"synthetic foreign backup"
    assert list(settings.DATA_DIR.iterdir()) == []


class DamagedCopy:
    def copy_to(self, path: Path) -> None:
        path.write_bytes(b"not SQLite")

    def is_intact(self, path: Path) -> bool:
        return False


def test_a_damaged_copy_keeps_a_problem_without_writing_a_backup(
    target: Path, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    monkeypatch.setattr(adapters, "database_copy", DamagedCopy(), raising=False)
    with pytest.raises(services.BackupError, match="toàn vẹn"):
        services.backup_now(now=NOW)
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.backup_problem_at) == ("damaged_copy", NOW)
    assert machine.last_backup_at is None
    assert not target.exists()
    assert list(settings.DATA_DIR.iterdir()) == []


@pytest.mark.parametrize("damaged", [True, False])
def test_a_failed_readback_deletes_only_the_new_backup(
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    damaged: bool,
) -> None:
    _claim_own_identity(target)
    target.mkdir(parents=True)
    previous = target / "desktop-20261208-000001.bak.age"
    previous.write_bytes(b"the previous backup")

    class DamagedReadback(adapters.BackupFolder):
        def read(self, name: str) -> bytes:
            if damaged:
                return b"damaged during delivery"
            return adapters.seal(gzip.compress(b"different from the copy"), SECRET)

    monkeypatch.setattr(
        adapters, "backup_folder", lambda machine: DamagedReadback(target, machine=machine)
    )
    with pytest.raises(services.BackupError, match="Không xác minh được"):
        services.backup_now(now=NOW)

    assert previous.read_bytes() == b"the previous backup"
    assert not (target / NAME).exists()
    machine = Machine.objects.get()
    assert machine.last_backup_at is None
    assert (machine.backup_problem, machine.backup_problem_at) == ("check_failed", NOW)


@pytest.mark.parametrize("what", ["does not open", "holds something else"])
def test_a_sealed_copy_that_is_not_the_database_is_never_written(
    target: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    services.backup_now(now=NOW - timedelta(days=1))  # leaves the identity file too
    before = [path.name for path in target.iterdir()]

    real_seal = adapters.seal

    def bad_seal(data: bytes, key: str) -> bytes:
        if what == "does not open":
            return real_seal(data, key)[:-1]
        return real_seal(gzip.compress(b"different from the copy"), key)

    monkeypatch.setattr(adapters, "seal", bad_seal)
    written: list[str] = []
    real = adapters.BackupFolder.write_new

    def noting(self: adapters.BackupFolder, name: str, data: bytes) -> None:
        written.append(name)
        real(self, name, data)

    monkeypatch.setattr(adapters.BackupFolder, "write_new", noting)
    with pytest.raises(services.BackupError, match="Không xác minh được"):
        services.backup_now(now=NOW)
    assert written == []
    assert [path.name for path in target.iterdir()] == before
    assert Machine.objects.get().backup_problem == "check_failed"


def test_no_machine_key_or_folder_has_a_fixed_error(
    keys: FakeKeys, drive: Path, settings: Settings
) -> None:
    with pytest.raises(CommandError, match="Bật đồng bộ"):
        call_command("backup_now")
    services.set_machine_name("desktop")
    with pytest.raises(CommandError, match="Chưa thấy chìa khóa đồng bộ"):
        call_command("backup_now")
    assert Machine.objects.get().backup_problem == BackupProblem.KEYS
    keys.set(SECRET)
    settings.SYNC_DIR = None
    with pytest.raises(CommandError, match="thư mục sao lưu trong thư mục đồng bộ"):
        call_command("backup_now")
    assert Machine.objects.get().backup_problem == "folder"
    assert list(drive.parent.iterdir()) == []


def test_automatic_backup_uses_local_days_and_manual_backup_can_repeat(target: Path) -> None:
    assert services.backup_if_due(now=NOW) == NAME
    assert services.backup_if_due(now=NOW + timedelta(seconds=1)) is None
    assert services.backup_now(now=NOW + timedelta(seconds=1)) == (
        "desktop-20261208-235959.bak.age"
    )
    assert services.backup_if_due(now=NOW + timedelta(seconds=2)) == (
        "desktop-20261209-000000.bak.age"
    )
    assert len(list(target.iterdir())) == 3


def test_same_second_cannot_replace_a_verified_file(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.backup_now(now=NOW)
    original = (target / NAME).read_bytes()
    make_fiction("Truyện CANARY-PRIVATE")
    second = services.backup_now(now=NOW)
    assert second == "desktop-20261208-235959.bak.age"
    assert (target / NAME).read_bytes() == original
    assert (target / second).is_file()

    # A concurrent file written between picking the name and write_new is never replaced.
    class RacingFolder(adapters.BackupFolder):
        def write_new(self, name: str, data: bytes) -> None:
            (self.path / name).write_bytes(b"written concurrently")
            super().write_new(name, data)

    monkeypatch.setattr(
        adapters, "backup_folder", lambda machine: RacingFolder(target, machine=machine)
    )
    with pytest.raises(services.BackupError, match="đã tồn tại"):
        services.backup_now(now=NOW)
    assert (target / "desktop-20261209-000000.bak.age").read_bytes() == b"written concurrently"


def test_a_second_machine_with_the_same_name_cannot_write_or_prune_backups(
    target: Path,
    drive: Path,
) -> None:
    target.mkdir(parents=True)
    previous = target / "desktop-20261208-000001.bak.age"
    previous.write_bytes(b"the earlier owner's backup")
    drive.mkdir()
    marker = bundle.make_machine_file(machine="desktop", machine_id=uuid4(), secret=SECRET)
    (drive / "desktop.machine.age").write_bytes(marker)

    with pytest.raises(services.BackupError, match="tên máy"):
        services.backup_now(now=NOW)

    assert list(target.iterdir()) == [previous]
    assert previous.read_bytes() == b"the earlier owner's backup"


def test_backup_removes_crash_left_database_copies(target: Path, settings: Settings) -> None:
    data_dir = Path(settings.DATA_DIR)
    old = (NOW - timedelta(hours=2)).timestamp()
    recent = (NOW - timedelta(minutes=15)).timestamp()

    stale_dirs = [
        data_dir / "pv-backup-old",
        data_dir / "pv-restore-old",
        data_dir / "pv-identity-old",
    ]
    for stale in stale_dirs:
        stale.mkdir()
        (stale / "copy.sqlite3").write_bytes(b"stale test copy")
        os.utime(stale, (old, old))

    kept_dirs = [
        data_dir / "PV-Backup",
        data_dir / "PV-backup-wrong-case",
        data_dir / "pv-rescue",
        data_dir / "unrelated",
    ]
    for folder in kept_dirs:
        folder.mkdir()
        os.utime(folder, (old, old))

    fresh = data_dir / "pv-backup-fresh"
    fresh.mkdir()
    os.utime(fresh, (recent, recent))

    ordinary_file = data_dir / "pv-backup-abcd1234"
    ordinary_file.write_bytes(b"a regular file")
    os.utime(ordinary_file, (old, old))

    assert services.backup_now(now=NOW) == NAME

    for stale in stale_dirs:
        assert not stale.exists()
    for folder in kept_dirs:
        assert folder.is_dir()
    assert fresh.is_dir()
    assert ordinary_file.read_bytes() == b"a regular file"


def test_restore_removes_crash_left_database_copies_before_reading(
    target: Path, settings: Settings
) -> None:
    name = services.backup_now(now=NOW)
    data_dir = Path(settings.DATA_DIR)
    live = data_dir / "vault.sqlite3"
    adapters.database_copy.copy_to(live)
    orphan = data_dir / "pv-restore-1234abcd"
    orphan.mkdir()
    (orphan / "copy.sqlite3").write_bytes(b"stale test copy")
    old = (NOW - timedelta(hours=2)).timestamp()
    os.utime(orphan, (old, old))

    def decline_restore(choice: services.RestoreChoice) -> bool:
        assert choice.backup.name == name
        assert not choice.given_up
        assert not orphan.exists()
        return False

    assert not services.restore_backup(name, now=NOW, confirm=decline_restore)


class StopOnFirstWait:
    def wait(self, timeout: float) -> bool:
        return True


def test_timer_attempts_backup_even_if_sync_fails_and_keeps_backup_problems(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def sync_failed(*, now: datetime) -> services.SyncResult:
        calls.append("sync")
        raise services.SyncFolderFailed

    timer = SyncTimer(now=lambda: NOW, stop=StopOnFirstWait(), run=sync_failed)
    with monkeypatch.context() as patch:
        patch.setattr(adapters, "database_copy", DamagedCopy(), raising=False)
        timer.loop()
    assert Machine.objects.get().backup_problem == "damaged_copy"
    timer.tick()
    assert calls == ["sync", "sync"]
    assert (target / NAME).is_file()
    assert not Machine.objects.get().backup_problem


def test_backup_command_prints_the_filename(target: Path) -> None:
    output = StringIO()
    call_command("backup_now", stdout=output)
    [written] = target.iterdir()
    assert written.name in output.getvalue()
    assert SECRET not in output.getvalue()


@pytest.mark.parametrize("mode", list(PrivacyMode))
def test_admin_backup_and_its_status_work_in_both_modes(target: Path, mode: PrivacyMode) -> None:
    make_fiction("Truyện CANARY-PRIVATE")
    client = make_owner_client()
    assert Client().post(BUTTON)["Location"].startswith("/admin/login/")
    assert not target.exists()
    if mode is PrivacyMode.PRIVATE:
        unlock(client)
    assert client.get(BUTTON).status_code == 405
    assert client.post(BUTTON)["Location"] == STATUS
    [file] = target.iterdir()
    page = client.get(STATUS).content.decode()
    assert "Sao lưu ngay" in page
    assert file.name in page
    assert SECRET not in page
    assert "CANARY-PRIVATE" not in page
    status = selectors.machine_status(mode=mode)
    assert status.last_backup_name == file.name
    assert not status.backup_problem


def test_the_backup_button_answers_that_it_is_done(target: Path) -> None:
    response = make_owner_client().post(BUTTON, follow=True)
    assert [(said.level, said.message) for said in response.context["messages"]] == [
        (messages.SUCCESS, "Đã sao lưu xong. Đợi Google Drive tải lên xong rồi hãy tắt máy.")
    ]


def test_the_backup_button_says_no_success_when_it_fails(target: Path, settings: Settings) -> None:
    settings.SYNC_DIR = None
    response = make_owner_client().post(BUTTON, follow=True)
    assert list(response.context["messages"]) == []
    assert "Không đọc hoặc ghi được thư mục sao lưu" in response.content.decode()


def test_backup_error_does_not_follow_the_owner_to_the_public_pin_page(
    target: Path,
    settings: Settings,
) -> None:
    settings.SYNC_DIR = None
    client = make_owner_client()
    unlock(client)
    failed = client.post(BUTTON)
    client.post("/privacy/lock/")
    pin_page = client.get("/privacy/unlock/?next=/admin/sync/machine/")
    message = "Không đọc hoặc ghi được thư mục sao lưu"
    assert message not in pin_page.content.decode()
    assert message in failed.content.decode()


def test_backup_if_due_retries_today_when_a_problem_is_kept(target: Path) -> None:
    assert services.backup_if_due(now=NOW) == NAME
    assert services.backup_if_due(now=NOW + timedelta(seconds=1)) is None

    Machine.objects.update(backup_problem=BackupProblem.FOLDER, backup_problem_at=NOW)
    retried = services.backup_if_due(now=NOW + timedelta(seconds=1))
    assert retried == "desktop-20261208-235959.bak.age"
    assert Machine.objects.get().backup_problem == ""
    assert services.backup_if_due(now=NOW + timedelta(seconds=1)) is None


@pytest.mark.parametrize("fail_on", ["delete", "list"])
def test_pruning_failure_after_good_backup_logs_warning_and_leaves_no_problem(
    fail_on: str,
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _claim_own_identity(target)
    target.mkdir(parents=True)
    # Four backups on the same day trigger pruning of the earliest one.
    for second in ("000000", "000001", "000002"):
        (target / f"desktop-20261208-{second}.bak.age").write_bytes(b"old")

    class FailingPruneFolder(adapters.BackupFolder):
        def __init__(self, path: Path, *, machine: str) -> None:
            super().__init__(path, machine=machine)
            self._list_calls = 0

        def names(self) -> list[str]:
            self._list_calls += 1
            if fail_on == "list" and self._list_calls >= 2:
                raise PermissionError("drive temporarily unreadable")
            return super().names()

        def delete(self, name: str) -> None:
            if fail_on == "delete":
                raise PermissionError("antivirus holding old backup")
            super().delete(name)

    monkeypatch.setattr(
        adapters, "backup_folder", lambda machine: FailingPruneFolder(target, machine=machine)
    )
    with caplog.at_level(logging.WARNING, logger="sync.backup"):
        assert services.backup_if_due(now=NOW) == NAME
    assert Machine.objects.get().backup_problem == ""
    assert any("PermissionError" in rec.message for rec in caplog.records)
    # The backup succeeded today without a problem, so backup_if_due is no longer due.
    assert services.backup_if_due(now=NOW + timedelta(seconds=1)) is None


def test_held_temporary_copy_never_fails_backup_or_restore_and_is_swept_later(
    target: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = Path(settings.DATA_DIR)
    scanned = ExitStack()
    real_copy = adapters.database_copy

    class ScannedCopy:
        def copy_to(self, path: Path) -> None:
            real_copy.copy_to(path)
            scanned.enter_context(path.open("rb"))

        def is_intact(self, path: Path) -> bool:
            return real_copy.is_intact(path)

    monkeypatch.setattr(adapters, "database_copy", ScannedCopy())
    with scanned:
        name = services.backup_now(now=NOW)
        [left_backup] = list(data_dir.glob("pv-backup-*"))
    assert Machine.objects.get().backup_problem == ""
    assert (target / name).exists()

    # An old staging directory held open (sorted first): backup and restore still go on,
    # another stale directory after it is swept immediately, and a later backup sweeps the held one.
    monkeypatch.setattr(adapters, "database_copy", real_copy)
    os.utime(left_backup, (0, 0))
    old = data_dir / "pv-backup-0-held"
    old.mkdir()
    held_file = old / "copy.sqlite3"
    held_file.write_bytes(b"plain copy")
    os.utime(old, (0, 0))
    other_old = data_dir / "pv-restore-z-free"
    other_old.mkdir()
    (other_old / "copy.sqlite3").write_bytes(b"plain copy")
    os.utime(other_old, (0, 0))

    with held_without_sharing(held_file):
        services.backup_now(now=NOW + timedelta(seconds=2))
        assert Machine.objects.get().backup_problem == ""
        # One held folder never stops sweeping other stale staging folders.
        assert not left_backup.exists()
        assert not other_old.exists()
        assert old.exists()
        # Restore also goes past the held old directory without failing in clear_backup_staging.
        monkeypatch.setattr(adapters, "offline_machine", lambda: adapters.NoMachine.NONE)
        assert (
            services.restore_backup(name, now=NOW + timedelta(seconds=3), confirm=lambda _: False)
            is False
        )
        assert old.exists()

    services.backup_now(now=NOW + timedelta(seconds=4))
    assert not old.exists()
