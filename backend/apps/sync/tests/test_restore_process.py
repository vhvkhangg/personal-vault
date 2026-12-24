"""The real restore command in its own process, as `scripts/restore.cmd` starts it: with
Django's start-up and system checks, which `call_command` skips. Temporary folders only."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import bundle, services
from apps.sync.models import Machine, OutgoingBundle
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET

BACKEND = Path(__file__).resolve().parents[3]
GARBAGE = b"not a database " * 500
# Real use with other places: the app keeps the folder itself, and no real Ollama can answer
# (one is set up all the same, as in real use).
CHILD_SETTINGS = """
from config.settings.dev import *

SYNC_DIR = None
OLLAMA_URL = "http://127.0.0.1:0"
"""
CHILD_APP_SETTINGS = """
from child_settings import *

SYNC_AUTOMATIC = True
"""

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("real_cipher")]


@dataclass
class Computer:
    drive: Path
    data: Path
    settings_dir: Path
    backup: str

    @property
    def live(self) -> Path:
        return self.data / "vault.sqlite3"

    def _environment(self, settings_module: str) -> dict[str, str]:
        """The dev settings with their places and the key store replaced."""
        return {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": settings_module,
            "PYTHONPATH": os.pathsep.join([str(self.settings_dir), str(BACKEND)]),
            "PYTHONUTF8": "1",
            "PV_DEV_DATA_DIR": str(self.data),
            "PV_DEV_SYNC_DIR": str(self.drive),
            "PV_SECRET_KEY": "test-only",
            "IDEAVERSE_PATH": str(self.settings_dir / "vault"),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        }

    def run(self, *arguments: str, answer: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(BACKEND / "manage.py"), "restore_backup", *arguments],
            env=self._environment("child_settings"),
            cwd=self.settings_dir,
            input=answer,
            capture_output=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )

    def start_app(self) -> subprocess.Popen[str]:
        """The app as waitress loads it, with automatic sync; it runs until it is killed."""
        return subprocess.Popen(
            [sys.executable, "-c", "import config.wsgi; print('ready', flush=True); input()"],
            env=self._environment("child_app_settings"),
            cwd=self.settings_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )


@pytest.fixture
def computer(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Computer:
    """A Drive folder with one backup of "desktop", and an empty data dir."""
    keys.set(SECRET)
    services.set_machine_name("desktop")
    make_fiction("Truyện CANARY-PRIVATE")
    backup = services.backup_now(now=NOW)
    settings_dir = tmp_path / "child"
    settings_dir.mkdir()
    (settings_dir / "child_settings.py").write_text(CHILD_SETTINGS, encoding="utf-8")
    (settings_dir / "child_app_settings.py").write_text(CHILD_APP_SETTINGS, encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    return Computer(drive.parent, data, settings_dir, backup)


@pytest.mark.parametrize("old", [None, GARBAGE], ids=["no database", "garbage"])
def test_the_real_command_lists_and_restores_without_a_readable_database(
    computer: Computer, old: bytes | None
) -> None:
    if old is not None:
        computer.live.write_bytes(old)
    folder = ("--folder", str(computer.drive))

    listed = computer.run("--list", *folder)
    assert (listed.returncode, listed.stderr) == (0, "")
    assert computer.backup in listed.stdout
    names = {path.name for path in computer.data.iterdir()}
    assert names == (set() if old is None else {"vault.sqlite3"})  # no -wal, no -shm
    assert old is None or computer.live.read_bytes() == old

    restored = computer.run(computer.backup, "--yes", *folder)
    assert (restored.returncode, restored.stderr) == (0, "")
    assert "Đã khôi phục" in restored.stdout
    assert "CANARY-PRIVATE" not in restored.stdout
    with closing(sqlite3.connect(computer.live)) as db:
        assert db.execute("SELECT name FROM sync_machine").fetchall() == [("desktop",)]
        assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (1,)
    aside = [path.read_bytes() for path in computer.data.glob("*.before-restore-*")]
    assert aside == ([] if old is None else [old])

    again = computer.run("--list")  # the folder is kept now
    assert (again.returncode, computer.backup in again.stdout) == (0, True)


def test_replaying_a_story_never_opens_the_live_database(computer: Computer) -> None:
    """Its text is indexed in the copy; the vectors, on a thread with a connection of its own,
    wait for the app."""
    make_fiction("Truyện sau CANARY-PRIVATE")
    assert services.sync_now(now=NOW + timedelta(minutes=1)).sent == 1
    folder = ("--folder", str(computer.drive))

    declined = computer.run(computer.backup, *folder, answer="no\n")
    assert (declined.returncode, "Đã hủy" in declined.stdout) == (0, True)
    assert "Vector run" not in declined.stderr
    assert {path.name for path in computer.data.iterdir()} == {"app.lock", "sync-folder.txt"}

    restored = computer.run(computer.backup, "--yes", *folder)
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

    refused = computer.run(computer.backup, "--yes")

    assert refused.returncode == 1
    assert services.SameMachineName.public_message in refused.stderr
    assert computer.live.read_bytes() == before
    assert there.read_bytes() == other
    names = {path.name for path in computer.data.iterdir()}
    assert names == {"app.lock", "vault.sqlite3", "sync-folder.txt"}


def test_one_program_at_a_time_until_windows_ends_it(computer: Computer) -> None:
    folder = ("--folder", str(computer.drive))
    app = computer.start_app()
    try:
        assert app.stdout is not None
        assert app.stdout.readline() == "ready\n"

        second = computer.start_app()
        said, error = second.communicate(timeout=120)
        assert (second.returncode, said) == (12, "")
        assert error.splitlines() == [
            "Personal Vault hoặc một lần khôi phục đang chạy trên máy này rồi."
        ]

        refused = computer.run(computer.backup, "--yes", *folder)
        assert refused.returncode == 1
        assert "Personal Vault đang chạy; hãy tắt app" in refused.stderr
        assert not (computer.data / "sync-folder.txt").exists()
    finally:
        app.kill()  # nothing in it can clean up
        app.communicate(timeout=120)

    assert computer.run(computer.backup, "--yes", *folder).returncode == 0
