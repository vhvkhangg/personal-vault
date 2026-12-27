"""When Windows Credential Manager refuses to let the key be read
(docs/modules/sync.md → The key (S5a) → Credential Manager cannot be read)."""

from __future__ import annotations

import html
import logging
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from shutil import copytree
from uuid import uuid4

import keyring
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import BackupProblem, Machine, ProblemKind, SyncProblem
from apps.sync.status_line import LineKind, status_line
from apps.sync.tests.damage import save_test_db
from apps.sync.tests.fakes import FakeKeys, files_under, key_at
from apps.sync.timer import SyncTimer
from shared.privacy import PrivacyMode
from shared.sync_folder import read_sync_folder
from tests.helpers import make_owner_client, unlock

T1 = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)
T2 = T1 + timedelta(minutes=5)
K1 = key_at(30)
SENTINEL = "WIN-CRED-SECRET-ERROR-DETAILS"
UNREADABLE_TEXT = (
    "Windows chưa cho đọc chìa khóa đã lưu trên máy này. Khởi động lại máy rồi thử lại."
)
SYNC_PAGE = "/admin/sync/machine/"
TURN_ON = f"{SYNC_PAGE}turn-on/"
SYNC_NOW = f"{SYNC_PAGE}sync-now/"

pytestmark = pytest.mark.django_db(transaction=True)


class _BackendError(Exception):
    pass


def _break_credential_manager(monkeypatch: pytest.MonkeyPatch, *, writes: list[str]) -> None:
    """Use the real CredentialManagerKeys with a backend whose `get_password` raises."""
    monkeypatch.setattr(adapters, "keys", adapters.CredentialManagerKeys())

    def fail_get(service: str, entry: str) -> str | None:
        raise _BackendError(f"{SENTINEL} {K1}")

    def record_set(service: str, entry: str, value: str) -> None:
        writes.append(value)

    monkeypatch.setattr(keyring, "get_password", fail_get)
    monkeypatch.setattr(keyring, "set_password", record_set)


def test_credential_manager_get_translates_backend_error_without_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[str] = []
    _break_credential_manager(monkeypatch, writes=writes)

    with pytest.raises(adapters.KeyStoreError) as exc:
        adapters.keys.get()
    assert SENTINEL not in str(exc.value)
    assert K1 not in str(exc.value)
    assert exc.value.__cause__ is None


def test_sync_backup_restore_and_page_work_with_key_files_without_writing_ring(
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    settings.DATA_DIR = data
    base = drive.parent
    adapters.write_key_file(base, K1)

    writes: list[str] = []
    _break_credential_manager(monkeypatch, writes=writes)

    with caplog.at_level(logging.DEBUG):
        services.turn_on(name="desktop", now=T1)
        make_fiction("Truyện mở bằng file chìa khóa CANARY-PRIVATE")
        assert services.sync_now(now=T1).sent == 1
        backup_name = services.backup_now(now=T1)
        assert services.open_secret(adapters.seal(b"ok", K1)) == b"ok"

        # Status page works without error or key leak and uses the unreadable-store text.
        client = make_owner_client()
        unlock(client)
        page = html.unescape(client.get(SYNC_PAGE).content.decode())
        assert (
            "Chìa khóa: có trong thư mục đồng bộ; "
            "Windows chưa cho đọc chìa khóa đã lưu trên máy này" in page
        )
        assert SENTINEL not in page
        assert K1 not in page
        assert "AGE-SECRET-KEY-1" not in page

        save_test_db(data / "vault.sqlite3")
        assert services.restore_backup(backup_name, now=T2) is True

    assert writes == []
    assert SENTINEL not in caplog.text
    assert K1 not in caplog.text
    assert "AGE-SECRET-KEY-1" not in caplog.text


def test_open_backup_works_with_key_files_when_key_store_is_unreadable(
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    without_test_app: None,
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    settings.DATA_DIR = data
    adapters.write_key_file(drive.parent, K1)

    writes: list[str] = []
    _break_credential_manager(monkeypatch, writes=writes)

    with caplog.at_level(logging.DEBUG):
        services.turn_on(name="desktop", now=T1)
        make_fiction("Truyện xem bản cũ CANARY-PRIVATE")
        services.backup_now(now=T1)
        stamp = services.own_backups(mode=PrivacyMode.PRIVATE)[0].stamp
        opened = services.open_backup(stamp, mode=PrivacyMode.PRIVATE, now=T1)
        assert opened.records

    assert writes == []
    assert SENTINEL not in caplog.text
    assert K1 not in caplog.text
    assert "AGE-SECRET-KEY-1" not in caplog.text


def test_unreadable_key_store_with_no_key_file_reports_spec_text_everywhere(
    google: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    writes: list[str] = []
    _break_credential_manager(monkeypatch, writes=writes)
    client = make_owner_client()
    unlock(client)

    with caplog.at_level(logging.DEBUG):
        # Turning on refuses before making any folder, key file or machine.
        with pytest.raises(services.KeyStoreUnreadable) as turn_on_exc:
            services.turn_on(folder=google, name="desktop", now=T1)
        assert turn_on_exc.value.public_message == UNREADABLE_TEXT
        assert not google.exists()
        assert not Machine.objects.exists()

        turn_on_page = html.unescape(
            client.post(TURN_ON, {"folder": str(google), "name": "desktop"}).content.decode()
        )
        assert UNREADABLE_TEXT in turn_on_page
        assert "AGE-SECRET-KEY-1" not in turn_on_page
        assert not google.exists()
        assert not Machine.objects.exists()

        # Folder that already has sync data (without key files) also shows the Windows text.
        with_data = tmp_path / "WithData"
        (with_data / adapters.FOLDER_NAME).mkdir(parents=True)
        (with_data / adapters.FOLDER_NAME / bundle.machine_file_name("laptop")).write_bytes(
            bundle.make_machine_file(machine="laptop", machine_id=uuid4(), secret=K1)
        )
        before_with_data = files_under(with_data)
        with pytest.raises(services.KeyStoreUnreadable) as data_exc:
            services.turn_on(folder=with_data, name="desktop", now=T1)
        assert data_exc.value.public_message == UNREADABLE_TEXT
        assert files_under(with_data) == before_with_data
        assert not Machine.objects.exists()

        # Now set up normally (app generates a key), then drop key files and break the store again.
        monkeypatch.setattr(keyring, "get_password", lambda service, entry: None)
        services.turn_on(folder=google, name="desktop", now=T1)
        backup_name = services.backup_now(now=T1)
        save_test_db(Path(tmp_path / "data" / "vault.sqlite3"))
        for key_file in google.glob("PV-Chia-khoa*.txt"):
            key_file.unlink()
        before_files = files_under(google)
        writes.clear()
        _break_credential_manager(monkeypatch, writes=writes)

        # Sync page shows the text without crashing or leaking anything.
        sync_page = html.unescape(client.get(SYNC_PAGE).content.decode())
        assert UNREADABLE_TEXT in sync_page
        assert SENTINEL not in sync_page
        assert K1 not in sync_page
        assert "AGE-SECRET-KEY-1" not in sync_page

        # `sync_now`, `POST /sync-now/` and `manage.py sync_now` report the text.
        with pytest.raises(services.KeyStoreUnreadable) as sync_exc:
            services.sync_now(now=T2)
        assert sync_exc.value.public_message == UNREADABLE_TEXT
        assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.OWN_PASSPHRASE

        post_sync = html.unescape(client.post(SYNC_NOW, follow=True).content.decode())
        assert UNREADABLE_TEXT in post_sync
        assert "AGE-SECRET-KEY-1" not in post_sync

        with pytest.raises(CommandError) as cmd_exc:
            call_command("sync_now", stdout=StringIO())
        assert str(cmd_exc.value) == UNREADABLE_TEXT

        # `open_secret`, `backup_now`, `restore_backup` and `open_backup` report the text.
        with pytest.raises(services.KeyStoreUnreadable) as open_exc:
            services.open_secret(adapters.seal(b"x", K1))
        assert open_exc.value.public_message == UNREADABLE_TEXT

        with pytest.raises(services.BackupError) as backup_exc:
            services.backup_now(now=T2)
        assert str(backup_exc.value) == UNREADABLE_TEXT
        assert backup_exc.value.problem == BackupProblem.KEYS
        assert Machine.objects.get().backup_problem == BackupProblem.KEYS

        with pytest.raises(services.BackupError) as restore_exc:
            services.restore_backup(backup_name, now=T2)
        assert str(restore_exc.value) == UNREADABLE_TEXT

        stamp = services.own_backups(mode=PrivacyMode.PRIVATE)[0].stamp
        with pytest.raises(services.BackupError) as old_exc:
            services.open_backup(stamp, mode=PrivacyMode.PRIVATE, now=T2)
        assert str(old_exc.value) == UNREADABLE_TEXT

    assert files_under(google) == before_files  # no key file made
    assert writes == []
    assert SENTINEL not in caplog.text
    assert K1 not in caplog.text
    assert "AGE-SECRET-KEY-1" not in caplog.text


def test_timer_sync_on_day_with_backup_records_problem_and_clears_when_key_store_recovers(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    services.turn_on(name="desktop", now=T1)
    saved_ring = keys.get()
    assert saved_ring is not None
    services.sync_now(now=T1)
    services.backup_now(now=T1)
    # Today already has a backup with no backup_problem.
    assert Machine.objects.get().backup_problem == ""
    assert status_line(mode=PrivacyMode.PUBLIC, now=T2).kind is LineKind.FINE

    # Drop the key file and make Credential Manager unreadable.
    for key_file in drive.parent.glob("PV-Chia-khoa*.txt"):
        key_file.unlink()
    writes: list[str] = []
    _break_credential_manager(monkeypatch, writes=writes)

    class _Once:
        def wait(self, timeout: float) -> bool:
            return True

    with caplog.at_level(logging.DEBUG):
        SyncTimer(now=lambda: T2, stop=_Once()).tick()

    # Backup was already done today, so backup_problem stays empty, yet sync recorded the problem.
    assert Machine.objects.get().backup_problem == ""
    assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.OWN_PASSPHRASE
    line = status_line(mode=PrivacyMode.PUBLIC, now=T2)
    assert line.kind is LineKind.TODO
    assert selectors.machine_status(mode=PrivacyMode.PUBLIC).key_text == UNREADABLE_TEXT

    # Once Windows lets the key be read again, the next sync clears the problem.
    monkeypatch.setattr(keyring, "get_password", lambda service, entry: saved_ring)
    services.sync_now(now=T2 + timedelta(minutes=1))
    assert not SyncProblem.objects.exists()
    assert status_line(mode=PrivacyMode.PUBLIC, now=T2 + timedelta(minutes=1)).kind is LineKind.FINE
    assert writes == []
    assert SENTINEL not in caplog.text
    assert saved_ring not in caplog.text
    assert "AGE-SECRET-KEY-1" not in caplog.text


def test_settled_machine_moving_to_copy_without_key_file_reports_unreadable_key_store(
    google: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    writes: list[str] = []
    monkeypatch.setattr(adapters, "keys", adapters.CredentialManagerKeys())
    stored_ring: list[str | None] = [None]
    monkeypatch.setattr(keyring, "get_password", lambda service, entry: stored_ring[0])
    monkeypatch.setattr(
        keyring, "set_password", lambda service, entry, value: stored_ring.__setitem__(0, value)
    )
    services.turn_on(folder=google, name="desktop", now=T1)
    make_fiction("Truyện trước khi đổi thư mục")
    assert services.sync_now(now=T1).sent == 1

    copy = google.with_name("CopyWithoutKey")
    copytree(google, copy)
    for key_file in copy.glob("PV-Chia-khoa*.txt"):
        key_file.unlink()
    _break_credential_manager(monkeypatch, writes=writes)

    with caplog.at_level(logging.DEBUG), pytest.raises(services.KeyStoreUnreadable) as refused:
        services.change_folder(folder=copy, now=T2)
    assert refused.value.public_message == UNREADABLE_TEXT
    assert read_sync_folder(Path(settings.DATA_DIR)) == google
    assert writes == []
    assert SENTINEL not in caplog.text
    assert "AGE-SECRET-KEY-1" not in caplog.text
