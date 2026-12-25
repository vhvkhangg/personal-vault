"""The real restore command, the restore server and the start of the app, each in its own process
as the scripts start them: with Django's start-up, and for the command its system checks, which
`call_command` skips. Temporary folders only (`computers.py`)."""

from __future__ import annotations

import socket
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, build_opener

import pytest
from django.core.management import call_command
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, services
from apps.sync.models import Machine, OutgoingBundle
from apps.sync.tests.computers import Computer, new_computer
from apps.sync.tests.damage import (
    execute,
    held_by_another_program,
    overwrite_pages,
    save_test_db,
)
from apps.sync.tests.fakes import FakeKeys, wait_until
from apps.sync.tests.laptop import NOW, SECRET
from shared.sync_folder import write_sync_folder

GARBAGE = b"not a database " * 500

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("without_test_app"),
]


@pytest.fixture
def computer(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Computer:
    """A Drive folder with one backup of "desktop", and an empty data dir."""
    keys.set(SECRET)
    services.set_machine_name("desktop")
    make_fiction("Truyện CANARY-PRIVATE")
    backup = services.backup_now(now=NOW)
    made = new_computer(tmp_path, drive=drive.parent)
    made.backup = backup
    return made


@pytest.mark.parametrize("old", [None, GARBAGE], ids=["no database", "garbage"])
def test_the_real_command_lists_and_restores_without_a_readable_database(
    computer: Computer, old: bytes | None
) -> None:
    if old is not None:
        computer.live.write_bytes(old)
    folder = ("--folder", str(computer.drive))

    listed = computer.run("restore_backup", "--list", *folder)
    assert (listed.returncode, listed.stderr) == (0, "")
    assert computer.backup in listed.stdout
    names = {path.name for path in computer.data.iterdir()}
    assert names == (set() if old is None else {"vault.sqlite3"})  # no -wal, no -shm
    assert old is None or computer.live.read_bytes() == old

    restored = computer.run("restore_backup", computer.backup, "--yes", *folder)
    assert (restored.returncode, restored.stderr) == (0, "")
    assert "Đã khôi phục" in restored.stdout
    assert "CANARY-PRIVATE" not in restored.stdout
    with closing(sqlite3.connect(computer.live)) as db:
        assert db.execute("SELECT name FROM sync_machine").fetchall() == [("desktop",)]
        assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (1,)
    aside = [path.read_bytes() for path in computer.data.glob("*.before-restore-*")]
    assert aside == ([] if old is None else [old])

    again = computer.run("restore_backup", "--list")  # the folder is kept now
    assert (again.returncode, computer.backup in again.stdout) == (0, True)


def test_replaying_a_story_never_opens_the_live_database(computer: Computer) -> None:
    """Its text is indexed in the copy; the vectors, on a thread with a connection of its own,
    wait for the app."""
    make_fiction("Truyện sau CANARY-PRIVATE")
    assert services.sync_now(now=NOW + timedelta(minutes=1)).sent == 1
    folder = ("--folder", str(computer.drive))

    declined = computer.run("restore_backup", computer.backup, *folder, answer="no\n")
    assert (declined.returncode, "Đã hủy" in declined.stdout) == (0, True)
    assert "Vector run" not in declined.stderr
    assert {path.name for path in computer.data.iterdir()} == {"app.lock", "sync-folder.txt"}

    restored = computer.run("restore_backup", computer.backup, "--yes", *folder)
    assert (restored.returncode, "Vector run" in restored.stderr) == (0, False)
    with closing(sqlite3.connect(computer.live)) as db:
        assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (2,)


def test_another_bundle_under_the_waiting_number_is_seen_with_broken_migration_tables(
    computer: Computer,
) -> None:
    """Which bundle a file holds is read with the copy's migrations, never the old database's."""
    [mine, other] = [
        bundle.make_bundle(
            [], machine="desktop", sequence=1, now=NOW + timedelta(minutes=minute), secret=SECRET
        )
        for minute in (1, 2)
    ]
    Machine.objects.update(sequence=1)
    OutgoingBundle.objects.create(sequence=1, data=mine, created_at=NOW)
    connection.ensure_connection()
    assert connection.connection is not None
    with closing(sqlite3.connect(computer.live)) as out:
        connection.connection.backup(out)
        out.execute("DROP TABLE django_migrations")
        out.commit()
    (computer.data / "sync-folder.txt").write_text(str(computer.drive), encoding="utf-8")
    there = computer.drive / "PV-Sync" / "desktop-000001.age"
    there.write_bytes(other)
    before = computer.live.read_bytes()

    refused = computer.run("restore_backup", computer.backup, "--yes")

    assert refused.returncode == 1
    assert services.SameMachineName.public_message in refused.stderr
    assert computer.live.read_bytes() == before
    assert there.read_bytes() == other
    names = {path.name for path in computer.data.iterdir()}
    assert names == {"app.lock", "vault.sqlite3", "sync-folder.txt"}


class Browser:
    """Asks the restore server as a browser does: with its cookie, one form at a time."""

    def __init__(self, port: int) -> None:
        self._address = f"http://127.0.0.1:{port}"
        self._opener = build_opener(HTTPCookieProcessor())

    def _open(self, path: str, form: dict[str, str] | None = None) -> tuple[str, str]:
        data = None if form is None else urlencode(form).encode()
        with self._opener.open(f"{self._address}{path}", data, timeout=30) as response:
            return response.url.removeprefix(self._address), response.read().decode()

    def see(self, path: str) -> tuple[str, str]:
        """Where the address leads, and the page there."""
        return self._open(path)

    def send(self, path: str, page: str, **values: str) -> str:
        token = page.split('name="csrfmiddlewaretoken" value="', 1)[1].split('"', 1)[0]
        return self._open(path, {"csrfmiddlewaretoken": token, **values})[1]

    def is_answered(self) -> bool:
        try:
            self._open("/khoi-phuc/")
        except OSError:
            return False
        return True

    def wait_for(self, text: str) -> str:
        """Refresh the page, as it does itself, until it says `text`."""
        seen: list[str] = []

        def is_there() -> bool:
            seen.append(self._open("/khoi-phuc/")[1])
            return text in seen[-1]

        wait_until(is_there, seconds=60)
        return seen[-1]


@pytest.fixture
def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def test_the_restore_server_restores_over_http_and_ends_with_the_code_that_opens_the_app(
    computer: Computer, free_port: int
) -> None:
    computer.live.write_bytes(GARBAGE)
    write_sync_folder(computer.data, computer.drive)
    browser = Browser(free_port)
    server = computer.start_restore_server(free_port)
    try:
        wait_until(browser.is_answered, seconds=60)
        where, page = browser.see("/admin/")  # the usual bookmark
        assert where == "/khoi-phuc/"
        assert computer.backup in page
        assert computer.live.read_bytes() == GARBAGE

        browser.send("/khoi-phuc/start/", page, name=computer.backup)
        asked = browser.wait_for("Không khôi phục</button>")
        job = asked.split('name="job" value="', 1)[1].split('"', 1)[0]
        browser.send("/khoi-phuc/answer/", asked, job=job, answer="yes")
        browser.wait_for('<a href="/admin/login/">')
        assert server.wait(timeout=60) == 11
    finally:
        server.kill()
        said, _ = server.communicate(timeout=60)
    assert "CANARY-PRIVATE" not in said
    with closing(sqlite3.connect(computer.live)) as db:
        assert db.execute("SELECT name FROM sync_machine").fetchall() == [("desktop",)]
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]

    with computer.app_running(), closing(sqlite3.connect(computer.live)) as db:
        assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (1,)


def test_the_restore_server_does_not_start_while_the_data_is_in_use(
    computer: Computer, free_port: int
) -> None:
    with held_by_another_program(computer.data):
        server = computer.start_restore_server(free_port)
        said, _ = server.communicate(timeout=120)
    assert server.returncode == 12
    assert "đang chạy trên máy này rồi." in said


# --- the start of the app ----------------------------------------------------------------------


def _applied(path: Path) -> set[tuple[str, str]]:
    with closing(sqlite3.connect(path)) as db:
        return set(db.execute("SELECT app, name FROM django_migrations"))


LAST_MIGRATION = ("sync", "0020_drop_early_hides")


def test_the_app_makes_its_tables_in_a_new_data_dir(computer: Computer) -> None:
    with computer.app_running():
        assert LAST_MIGRATION in _applied(computer.live)
        with closing(sqlite3.connect(computer.live)) as db:
            assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (0,)


@pytest.fixture
def older(computer: Computer) -> Computer:
    """Its database was last used by an older app."""
    save_test_db(computer.live)
    with adapters.restore_connection(computer.live):
        call_command("migrate", "sync", "0019", verbosity=0)
    assert LAST_MIGRATION not in _applied(computer.live)
    return computer


def test_the_app_migrates_an_older_database(older: Computer) -> None:
    with older.app_running():
        assert LAST_MIGRATION in _applied(older.live)
        with closing(sqlite3.connect(older.live)) as db:
            assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (1,)


CANNOT_OPEN = (
    "File dữ liệu của Personal Vault bị hỏng nên không mở được app; trang khôi phục sẽ mở lại."
)


def _garbage(path: Path) -> None:
    path.write_bytes(GARBAGE)


def _first_pages_overwritten(path: Path) -> None:
    overwrite_pages(path, "type = 'table' AND rootpage > 0")


@pytest.mark.parametrize("damage", [_garbage, _first_pages_overwritten])
def test_the_app_that_cannot_open_a_damaged_database_ends_with_the_code_of_the_restore_page(
    older: Computer, damage: Callable[[Path], None]
) -> None:
    # As the app leaves it; a copy made by a test is not in this mode, and opening it sets it.
    execute(older.live, "PRAGMA journal_mode=WAL")
    damage(older.live)
    before = older.live.read_bytes()

    app = older.start_app()
    _, error = app.communicate(timeout=120)

    assert app.returncode == 10
    assert CANNOT_OPEN in error.splitlines()
    assert "Traceback" not in error
    assert "CANARY-PRIVATE" not in error
    assert older.live.read_bytes() == before


def test_an_update_that_fails_on_a_whole_database_ends_with_its_own_error(
    older: Computer,
) -> None:
    execute(
        older.live,
        "CREATE TRIGGER broken BEFORE INSERT ON django_migrations "
        "BEGIN SELECT RAISE(ABORT, 'synthetic broken update'); END",
    )

    app = older.start_app()
    _, error = app.communicate(timeout=120)

    assert app.returncode == 1
    assert "synthetic broken update" in error
    assert CANNOT_OPEN not in error


@pytest.mark.parametrize("has_database", [True, False])
def test_the_app_makes_and_changes_no_file_while_the_data_is_in_use(
    older: Computer, has_database: bool
) -> None:
    if not has_database:
        older.live.unlink()
    # The marker of the restore that is at work: not one to put right.
    (older.data / adapters.RESTORE_MARKER_FILENAME).write_bytes(b"20261201-160000")
    with held_by_another_program(older.data):
        before = _all_but_the_lock(older.data)
        app = older.start_app()
        app.communicate(timeout=120)
        assert app.returncode == 12
        assert _all_but_the_lock(older.data) == before


def _all_but_the_lock(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.name != "app.lock"}


def test_the_app_first_puts_a_cut_off_restore_right(older: Computer) -> None:
    stamp = "20261201-160000"
    older.live.rename(older.data / f"vault.sqlite3.before-restore-{stamp}")
    (older.data / adapters.RESTORE_MARKER_FILENAME).write_text(stamp, encoding="utf-8")
    with older.app_running():
        assert not (older.data / adapters.RESTORE_MARKER_FILENAME).exists()
        with closing(sqlite3.connect(older.live)) as db:
            assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (1,)
        assert LAST_MIGRATION in _applied(older.live)


def test_one_program_at_a_time_until_windows_ends_it(computer: Computer) -> None:
    folder = ("--folder", str(computer.drive))
    with computer.app_running():
        second = computer.start_app()
        said, error = second.communicate(timeout=120)
        assert (second.returncode, said) == (12, "")
        assert error.splitlines() == [
            "Personal Vault hoặc một lần khôi phục đang chạy trên máy này rồi."
        ]

        refused = computer.run("restore_backup", computer.backup, "--yes", *folder)
        assert refused.returncode == 1
        assert "Personal Vault đang chạy; hãy tắt app" in refused.stderr
        assert not (computer.data / "sync-folder.txt").exists()

    assert computer.run("restore_backup", computer.backup, "--yes", *folder).returncode == 0
