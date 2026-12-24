"""One program at a time uses the data (docs/modules/sync.md → Restore from the app (S8)). The
real processes are in `test_restore_process.py`."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from pytest_django.fixtures import Settings

from apps.sync import adapters, services
from apps.sync.tests.damage import held_by_another_program, save_test_db
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET

RUNNING = "Personal Vault đang chạy; hãy tắt app trước khi khôi phục."


@pytest.fixture
def data(tmp_path: Path, settings: Settings) -> Path:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    return tmp_path / "data"


def _is_free(data: Path) -> bool:
    try:
        with held_by_another_program(data):
            return True
    except PermissionError:
        return False


def test_the_lock_is_refused_while_another_program_holds_it(data: Path) -> None:
    with held_by_another_program(data):
        assert adapters.app_lock.take() is False
    assert adapters.app_lock.take() is True
    assert not _is_free(data)
    adapters.app_lock.release()
    assert _is_free(data)
    assert (data / "app.lock").exists()  # never deleted


def test_a_process_that_holds_the_lock_goes_on_and_keeps_it_to_the_end(data: Path) -> None:
    assert adapters.app_lock.take()
    assert adapters.app_lock.take()
    adapters.app_lock.release()
    assert not _is_free(data)
    adapters.app_lock.release()
    assert _is_free(data)


@pytest.fixture
def backup(keys: FakeKeys, drive: Path, data: Path, settings: Settings) -> str:
    settings.DATA_DIR = data  # `drive` set its own
    keys.set(SECRET)
    services.set_machine_name("desktop")
    name = services.backup_now(now=NOW)
    save_test_db(data / "vault.sqlite3")
    return name


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("answer", ["yes", "no"])
def test_the_restore_command_holds_the_lock_while_it_waits_for_the_answer(
    backup: str, data: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    free: list[bool] = []

    def reply() -> str:
        free.append(_is_free(data))
        return answer

    monkeypatch.setattr("builtins.input", reply)
    call_command("restore_backup", backup, stdout=StringIO())
    assert free == [False]
    assert _is_free(data)


@pytest.mark.django_db(transaction=True)
def test_a_refused_restore_frees_the_lock(backup: str, data: Path) -> None:
    with pytest.raises(CommandError):
        call_command("restore_backup", "desktop-20200101-000000.bak.age", stdout=StringIO())
    assert _is_free(data)


@pytest.mark.django_db(transaction=True)
def test_the_restore_is_refused_while_the_app_runs_but_the_list_is_not(
    backup: str, data: Path
) -> None:
    before = (data / "vault.sqlite3").read_bytes()
    with held_by_another_program(data):
        with pytest.raises(CommandError) as refusal:
            call_command("restore_backup", backup, "--yes", stdout=StringIO())
        assert str(refusal.value) == RUNNING
        output = StringIO()
        call_command("restore_backup", "--list", stdout=output)
        assert backup in output.getvalue()
    assert (data / "vault.sqlite3").read_bytes() == before


@pytest.mark.django_db(transaction=True)
def test_a_restore_in_the_process_that_holds_the_lock_goes_on(backup: str, data: Path) -> None:
    """The restore page holds it for as long as it runs."""
    assert adapters.app_lock.take()
    try:
        assert services.restore_backup(backup, now=NOW)
        assert not _is_free(data)
    finally:
        adapters.app_lock.release()


@pytest.mark.django_db(transaction=True)
def test_a_lock_file_that_cannot_be_opened_stops_the_restore(backup: str, data: Path) -> None:
    (data / "app.lock").mkdir()
    with pytest.raises(services.BackupError, match="Chương trình khác đang giữ file dữ liệu"):
        services.restore_backup(backup, now=NOW)
