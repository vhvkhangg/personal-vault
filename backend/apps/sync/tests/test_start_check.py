"""What `scripts/start.cmd` starts: the look at the data before anything opens it, and the script
itself, read and never run (docs/modules/sync.md → Restore from the app (S8), At the start)."""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from shutil import copyfile

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.management import CommandError, call_command
from pytest_django.fixtures import Settings
from pytest_django.plugin import DjangoDbBlocker

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, services
from apps.sync.models import Machine
from apps.sync.tests.damage import (
    MACHINE_TABLE,
    cut_off_while_writing,
    held_by_another_program,
    held_without_sharing,
    overwrite_pages,
    save_test_db,
)
from apps.sync.tests.fakes import FakeDriveFinder, FakeKeys, make_unreadable
from apps.sync.tests.laptop import NOW, SECRET
from shared.sync_folder import write_sync_folder

START_APP, FAILED = 0, 1
OPEN_RESTORE = int(services.ExitCode.OPEN_RESTORE)
ALREADY_RUNNING = int(services.ExitCode.ALREADY_RUNNING)
LOCKED = (
    "Chương trình khác đang giữ file dữ liệu của app. Tắt nó (hoặc khởi động lại máy) rồi thử lại."
)
RUNNING = "Personal Vault hoặc một lần khôi phục đang chạy trên máy này rồi."


@dataclass
class Computer:
    """Its database was saved, and Google Drive holds a backup of it."""

    data: Path
    google: Path
    blocker: DjangoDbBlocker

    @property
    def live(self) -> Path:
        return self.data / "vault.sqlite3"

    def check(self) -> tuple[int, str]:
        """The exit code and the message, without Django ever opening a database."""
        errors = StringIO()
        with self.blocker.block(), pytest.raises(SystemExit) as ended:
            call_command("start_check", stderr=errors)
        code = ended.value.code
        assert isinstance(code, int)
        return int(code), errors.getvalue().strip()

    def files(self) -> dict[str, bytes]:
        return {
            path.name: path.read_bytes()
            for path in self.data.iterdir()
            if path.is_file() and path.name != "app.lock"
        }


@pytest.fixture
def computer(
    transactional_db: None,
    django_db_blocker: DjangoDbBlocker,
    keys: FakeKeys,
    google: Path,
    settings: Settings,
) -> Computer:
    data = Path(settings.DATA_DIR)
    google.mkdir()
    write_sync_folder(data, google)
    keys.set(SECRET)
    services.set_machine_name("desktop")
    make_fiction("Truyện CANARY-PRIVATE")
    services.backup_now(now=NOW)
    save_test_db(data / "vault.sqlite3")
    return Computer(data, google, django_db_blocker)


def _with_a_wal(pc: Computer) -> None:
    """The app was closed with its window: rows are still only in the `-wal`."""
    aside = pc.data / "open.sqlite3"
    pc.live.rename(aside)
    with closing(sqlite3.connect(aside)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("UPDATE sync_machine SET sequence = 7")
        db.commit()
        for suffix in ("", "-wal"):
            content = aside.with_name(aside.name + suffix).read_bytes()
            pc.live.with_name(pc.live.name + suffix).write_bytes(content)
    aside.unlink()


def _without_a_machine(pc: Computer) -> None:
    Machine.objects.all().delete()
    pc.live.unlink()
    save_test_db(pc.live)


def _cut_off_while_writing(pc: Computer) -> None:
    cut_off_while_writing(pc.live)


@pytest.mark.parametrize(
    "change", [lambda pc: None, _with_a_wal, _cut_off_while_writing, _without_a_machine]
)
def test_a_whole_database_starts_the_app_also_when_backups_exist(
    computer: Computer, change: Callable[[Computer], None]
) -> None:
    change(computer)
    before = computer.files()
    assert computer.check() == (START_APP, "")
    assert computer.files() == before


def test_an_antivirus_that_still_reads_the_copy_is_no_reason_to_stop(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_a_wal(computer)
    scanned = ExitStack()

    def copy_and_scan(source: Path, target: Path) -> None:
        copyfile(source, target)
        scanned.enter_context(target.open("rb"))  # others may read it, nobody can delete it

    monkeypatch.setattr(adapters, "copyfile", copy_and_scan)
    with scanned:
        assert computer.check() == (START_APP, "")
        [left] = computer.data.glob("pv-identity-*")
    monkeypatch.setattr(adapters, "copyfile", copyfile)
    os.utime(left, (0, 0))
    assert computer.check() == (START_APP, "")
    assert not left.exists()  # a later start takes what stayed


def _delete(pc: Computer) -> None:
    pc.live.unlink()


def _empty(pc: Computer) -> None:
    pc.live.write_bytes(b"")


def _without_tables(pc: Computer) -> None:
    pc.live.unlink()
    with closing(sqlite3.connect(pc.live)) as db:
        db.execute("PRAGMA user_version=1")
        db.commit()


no_database = pytest.mark.parametrize("lose", [_delete, _empty, _without_tables])


@no_database
def test_no_database_but_a_backup_opens_the_restore_page(
    computer: Computer, lose: Callable[[Computer], None]
) -> None:
    lose(computer)
    before = computer.files()
    assert computer.check() == (OPEN_RESTORE, "")
    assert computer.files() == before


@no_database
@pytest.mark.parametrize("folder", ["none", "no backup in it", "found, no backup in it"])
def test_no_database_and_no_backup_is_the_first_use(
    computer: Computer,
    monkeypatch: pytest.MonkeyPatch,
    lose: Callable[[Computer], None],
    folder: str,
) -> None:
    lose(computer)
    if folder != "none":
        for path in (computer.google / "PV-Backup").iterdir():
            path.unlink()
    if folder == "found, no backup in it":
        monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder(computer.google))
    if folder != "no backup in it":
        (computer.data / "sync-folder.txt").unlink()
        if folder == "none":
            monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder())
    assert computer.check() == (START_APP, "")


def test_no_database_and_a_backup_in_a_folder_found_opens_the_restore_page(
    computer: Computer,
) -> None:
    computer.live.unlink()
    (computer.data / "sync-folder.txt").unlink()
    assert computer.check() == (OPEN_RESTORE, "")


@pytest.mark.parametrize("state", ["gone", "unreadable"])
def test_no_database_and_a_folder_that_cannot_be_read_opens_the_restore_page(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    computer.live.unlink()
    if state == "gone":
        write_sync_folder(computer.data, computer.google.with_name("Gone"))
    else:
        make_unreadable(monkeypatch, computer.google / "PV-Backup")
    assert computer.check() == (OPEN_RESTORE, "")


def _garbage(pc: Computer) -> None:
    pc.live.write_bytes(b"not a database " * 500)


def _bad_sector(pc: Computer) -> None:
    overwrite_pages(pc.live, MACHINE_TABLE)


def _cut_short(pc: Computer) -> None:
    whole = pc.live.read_bytes()
    pc.live.write_bytes(whole[: len(whole) // 2 // 4096 * 4096])


@pytest.mark.parametrize("damage", [_garbage, _bad_sector, _cut_short])
@pytest.mark.parametrize("has_backup", [True, False])
def test_a_damaged_database_opens_the_restore_page(
    computer: Computer, damage: Callable[[Computer], None], has_backup: bool
) -> None:
    damage(computer)
    if not has_backup:
        (computer.data / "sync-folder.txt").unlink()
        for path in (computer.google / "PV-Backup").iterdir():
            path.unlink()
    before = computer.files()
    assert computer.check() == (OPEN_RESTORE, "")
    assert computer.files() == before


def test_a_database_held_by_another_program_is_said(computer: Computer) -> None:
    with held_without_sharing(computer.live):
        assert computer.check() == (FAILED, LOCKED)


@pytest.mark.parametrize("is_marked", [False, True])
def test_nothing_starts_and_nothing_is_touched_while_the_data_is_in_use(
    computer: Computer, is_marked: bool
) -> None:
    computer.live.unlink()
    old = computer.data / "pv-restore-1234abcd"
    old.mkdir()
    os.utime(old, (0, 0))
    if is_marked:  # a restore swaps the files right now
        (computer.data / adapters.RESTORE_MARKER_FILENAME).write_bytes(b"20261201-160000")
    before = computer.files()
    with held_by_another_program(computer.data):
        assert computer.check() == (ALREADY_RUNNING, RUNNING)
    assert computer.files() == before
    assert old.exists()


def test_the_restore_command_keeps_its_own_sentence_of_a_second_start(computer: Computer) -> None:
    [backup] = (computer.google / "PV-Backup").iterdir()
    with held_by_another_program(computer.data), pytest.raises(CommandError) as refused:
        call_command("restore_backup", backup.name, "--yes")
    assert str(refused.value) == "Personal Vault đang chạy; hãy tắt app trước khi khôi phục."


def test_the_data_is_free_again_after_the_check(computer: Computer) -> None:
    computer.check()
    with held_by_another_program(computer.data):
        pass


@pytest.mark.parametrize("is_held", [False, True])
def test_old_temporary_copies_go_on_a_computer_that_never_makes_a_backup(
    computer: Computer, is_held: bool
) -> None:
    _without_a_machine(computer)
    for name, age in (("pv-restore-old", 0), ("pv-backup-new", None)):
        folder = computer.data / name
        folder.mkdir()
        (folder / "copy.sqlite3").write_bytes(b"plain copy")
        if age is not None:
            os.utime(folder, (age, age))
    old = computer.data / "pv-restore-old"
    with held_without_sharing(old / "copy.sqlite3") if is_held else nullcontext():
        assert computer.check()[0] == START_APP  # one that cannot go now goes another time
    assert old.exists() is is_held
    assert (computer.data / "pv-backup-new").exists()


# --- scripts/start.cmd ----------------------------------------------------------------------

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "start.cmd"
PROD, RESTORE = "config.settings.prod", "config.settings.prod_restore"


def _parts() -> dict[str, str]:
    """The script by label; what comes before the first one is "start"."""
    text = "\n".join(
        line
        for line in SCRIPT.read_text(encoding="utf-8").splitlines()
        if not line.lower().startswith("rem ")
    )
    first, *rest = re.split(r"^:(\w+)$", text, flags=re.MULTILINE)
    return {"start": first, **dict(zip(rest[::2], rest[1::2], strict=True))}


def _next_steps(part: str) -> dict[int, str]:
    """Where each exit code leads."""
    found = re.findall(r'^if "%PV_CODE%"=="(\d+)" goto :(\w+)$', part, flags=re.MULTILINE)
    return {int(code): label for code, label in found}


def test_the_start_script_follows_the_exit_codes() -> None:
    code = services.ExitCode
    parts = _parts()
    assert _next_steps(parts["start"]) == {
        0: "app",
        code.OPEN_RESTORE: "restore",
        code.ALREADY_RUNNING: "running",
    }
    assert _next_steps(parts["app"]) == {
        0: "eof",  # stopped by the owner
        code.OPEN_RESTORE: "restore",
        code.ALREADY_RUNNING: "running",
    }
    assert _next_steps(parts["restore"]) == {
        0: "eof",
        code.OPEN_APP: "app",
        code.ALREADY_RUNNING: "running",
    }
    for name in ("start", "app", "restore"):
        assert parts[name].rstrip().endswith("goto :error")  # any other code


@pytest.mark.parametrize(
    ("name", "settings_module", "program"),
    [
        ("start", PROD, r"backend\manage.py start_check"),
        ("app", PROD, "config.wsgi:application"),
        ("restore", RESTORE, "config.wsgi_restore:application"),
    ],
)
def test_each_step_sets_its_own_settings_and_keeps_its_exit_code(
    name: str, settings_module: str, program: str
) -> None:
    lines = [line for line in _parts()[name].splitlines() if line]
    [at] = [number for number, line in enumerate(lines) if line.startswith("uv run")]
    assert program in lines[at]
    assert "||" not in lines[at]
    assert f'set "DJANGO_SETTINGS_MODULE={settings_module}"' in lines[:at]
    assert lines[at + 1] == 'set "PV_CODE=%errorlevel%"'


def test_the_browser_is_opened_once_per_window_and_no_step_migrates_outside_the_lock() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    parts = _parts()
    # Also when another window serves it: that one may still be migrating.
    for name in ("app", "restore", "running"):
        assert "call :browser" in parts[name]
        assert "start " not in parts[name]
    assert "if defined PV_OPENED goto :eof" in parts["browser"]
    assert 'set "PV_OPENED=1"' in parts["browser"]
    assert "uv run" not in parts["running"]
    assert "migrate" not in text


@pytest.mark.parametrize(
    ("argument", "mode"),
    [("", {"PV_TRY": "", "PV_PORT": "8765"}), ("try", {"PV_TRY": "1", "PV_PORT": "8766"})],
)
def test_the_start_script_takes_its_mode_from_its_argument_whatever_was_inherited(
    argument: str, mode: dict[str, str]
) -> None:
    lines = _parts()["start"].splitlines()
    first_run = next(number for number, line in enumerate(lines) if line.startswith("uv run"))
    values = {"PV_TRY": "inherited", "PV_PORT": "inherited"}
    for line in lines[:first_run]:
        found = re.fullmatch(r'(?:if "%~1"=="(\w+)" )?set "(PV_TRY|PV_PORT)=(\w*)"', line)
        if found and found[1] in (None, argument):
            values[found[2]] = found[3]
    assert values == mode
    # No other line, in any form, sets either of them.
    setting = re.findall(r'set "?PV_(?:TRY|PORT)=', SCRIPT.read_text(encoding="utf-8"))
    assert len(setting) == 4


def test_the_restore_command_of_the_owner_is_never_a_try_run() -> None:
    lines = SCRIPT.with_name("restore.cmd").read_text(encoding="utf-8").splitlines()
    [run] = [number for number, line in enumerate(lines) if line.startswith("uv run")]
    assert 'set "PV_TRY="' in lines[:run]


# --- scripts/try.cmd ------------------------------------------------------------------------

TRY_SCRIPT = SCRIPT.with_name("try.cmd")
# Only the marker says that the set-up went through: a missing database alone is a case to try.
SET_UP_DONE = 'if exist "%LOCALAPPDATA%\\PersonalVault-try\\ready.txt" goto :run'
MARK_DONE = 'echo ready>"%LOCALAPPDATA%\\PersonalVault-try\\ready.txt" || goto :error'


def _try_lines() -> list[str]:
    text = TRY_SCRIPT.read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line and not line.lower().startswith("rem ")]


def test_the_try_script_sets_its_switch_before_anything_runs_and_leaves_the_port() -> None:
    lines = _try_lines()
    assert lines[:4] == ["@echo off", "setlocal", 'cd /d "%~dp0.."', 'set "PV_TRY=1"']
    assert not any("PV_PORT" in line for line in lines)


def test_the_try_script_sets_up_again_until_the_account_is_made() -> None:
    lines = _try_lines()
    check, run, error = (lines.index(line) for line in (SET_UP_DONE, ":run", ":error"))
    made = lines[check + 1 : run]
    assert [line.split("manage.py ")[1].split()[0] for line in made if "manage.py" in line] == [
        "migrate",
        "createsuperuser",
    ]
    assert all(line.endswith(" || goto :error") for line in made if line.startswith("uv run"))
    assert 'set "DJANGO_SETTINGS_MODULE=config.settings.prod"' in made
    assert 'set "PYTHONPATH=%CD%\\backend"' in made
    assert (
        'if not exist "%LOCALAPPDATA%\\PersonalVault-try\\" '
        'mkdir "%LOCALAPPDATA%\\PersonalVault-try" || goto :error'
    ) in made
    # The marker comes last, after the account: a step that fails jumps past it.
    assert "createsuperuser" in made[-2]
    assert made[-1] == MARK_DONE
    assert [line for line in lines if "ready.txt" in line] == [SET_UP_DONE, MARK_DONE]
    password = next(at for at, line in enumerate(made) if "DJANGO_SUPERUSER_PASSWORD=" in line)
    assert password < len(made) - 2
    assert not any("manage.py" in line for line in lines[:check] + lines[run:])
    assert lines[run + 1 : error] == ['call "%~dp0start.cmd" try', "exit /b %errorlevel%"]
    assert lines[-1] == "exit /b 1"


def test_the_try_script_forgets_the_key_of_an_older_vault_before_a_set_up() -> None:
    from apps.finance import adapters as finance_adapters

    lines = _try_lines()
    forget = [line for line in lines if "cmdkey" in line]
    # Exactly the entries of a try run (test_settings.py), never the real ones; there may be none.
    # `keyring` moves an entry it saves over to `user@service`, and reads it when the first is gone.
    gmail_service = f"PersonalVault-try{finance_adapters.GMAIL_KEY_SERVICE_SUFFIX}"
    assert forget == [
        f"cmdkey /delete:{entry} >nul 2>&1"
        for entry in (
            "PersonalVault-try",
            f"{adapters.KEY_ENTRY}@PersonalVault-try",
            gmail_service,
            f"{finance_adapters.GMAIL_KEY_ENTRY}@{gmail_service}",
        )
    ]
    [migrate] = [line for line in lines if "manage.py migrate" in line]
    first, last = lines.index(forget[0]), lines.index(forget[-1])
    assert lines.index(SET_UP_DONE) < first < last < lines.index(migrate)


@pytest.mark.django_db
def test_the_account_command_of_the_try_script_makes_an_account_that_can_log_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = _try_lines()
    [command] = [line for line in lines if "createsuperuser" in line]
    [password] = re.findall(
        r'^set "DJANGO_SUPERUSER_PASSWORD=(.+)"$', "\n".join(lines), flags=re.MULTILINE
    )
    monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", password)
    arguments = command.removesuffix(" || goto :error").split("createsuperuser ")[1].split()

    call_command("createsuperuser", *arguments, stdout=StringIO())

    user = get_user_model().objects.get(username="try")
    assert user.check_password(password)
    validate_password(password, user)
