"""Full-disk error reporting across start_check, backup, restore and migrate_data
(docs/modules/sync.md → One status line (S10), What changes beside it)."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from pytest_django.fixtures import Settings

from apps.sync import adapters, services
from apps.sync.adapters import LiveDatabase, NoMachine
from apps.sync.services.backup import _NOT_REPLACED_MESSAGE, LOCKED_MESSAGE
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET

DISK_FULL = "Ổ đĩa của máy này gần đầy (còn dưới 1 GB). Dọn bớt ổ đĩa rồi thử lại."


def _set_disk(monkeypatch: pytest.MonkeyPatch, *, nearly_full: bool) -> None:
    monkeypatch.setattr(adapters, "is_disk_nearly_full", lambda: nearly_full)


@pytest.mark.parametrize("nearly_full", [True, False])
def test_hold_data_reports_disk_full_when_nearly_full(
    nearly_full: bool, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.DATA_DIR = tmp_path
    _set_disk(monkeypatch, nearly_full=nearly_full)

    def fail_take() -> bool:
        raise OSError("no space left")

    monkeypatch.setattr(adapters.app_lock, "take", fail_take)
    with pytest.raises(services.BackupError) as refused:
        services.hold_data()
    assert str(refused.value) == (DISK_FULL if nearly_full else LOCKED_MESSAGE)


@pytest.mark.parametrize("nearly_full", [True, False])
def test_finish_cut_off_restore_reports_disk_full_when_nearly_full(
    nearly_full: bool, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.DATA_DIR = tmp_path
    _set_disk(monkeypatch, nearly_full=nearly_full)

    def fail_check() -> bool:
        raise OSError("no space left")

    monkeypatch.setattr(adapters, "is_restore_cut_off", fail_check)
    with pytest.raises(services.BackupError) as refused:
        services.finish_cut_off_restore()
    assert str(refused.value) == (DISK_FULL if nearly_full else LOCKED_MESSAGE)


@pytest.mark.parametrize("nearly_full", [True, False])
def test_list_backups_known_machine_locked_reports_disk_full_when_nearly_full(
    nearly_full: bool, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.DATA_DIR = tmp_path
    _set_disk(monkeypatch, nearly_full=nearly_full)
    monkeypatch.setattr(adapters, "offline_machine", lambda: NoMachine.LOCKED)
    with pytest.raises(services.BackupError) as refused:
        services.list_backups()
    assert str(refused.value) == (DISK_FULL if nearly_full else LOCKED_MESSAGE)


@pytest.mark.django_db
@pytest.mark.parametrize("nearly_full", [True, False])
def test_restore_replace_failure_reports_disk_full_when_nearly_full(
    nearly_full: bool,
    keys: FakeKeys,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    name = services.backup_now(now=NOW)
    _set_disk(monkeypatch, nearly_full=nearly_full)
    monkeypatch.setattr(adapters, "offline_machine", lambda: NoMachine.NONE)

    def fail_install(path: Path, *, stamp: str) -> None:
        raise OSError("no space left")

    monkeypatch.setattr(adapters, "install_restore", fail_install)
    with pytest.raises(services.BackupError) as refused:
        services.restore_backup(name, now=NOW)
    assert str(refused.value) == (DISK_FULL if nearly_full else _NOT_REPLACED_MESSAGE)


@pytest.mark.parametrize("nearly_full", [True, False])
def test_start_check_locked_database_exits_with_code_1_and_expected_message(
    nearly_full: bool, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.DATA_DIR = tmp_path
    _set_disk(monkeypatch, nearly_full=nearly_full)
    monkeypatch.setattr(adapters, "live_database", lambda: LiveDatabase.LOCKED)

    stderr = StringIO()
    with pytest.raises(SystemExit) as exited:
        call_command("start_check", stderr=stderr)
    assert exited.value.code == 1
    assert stderr.getvalue().strip() == (DISK_FULL if nearly_full else LOCKED_MESSAGE)
