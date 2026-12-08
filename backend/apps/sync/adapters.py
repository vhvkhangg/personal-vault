"""External systems behind small adapters (Pattern: Adapter; docs/modules/sync.md →
Slices 2 and 3): the key store (Windows Credential Manager through `keyring`), the cipher
(age passphrase encryption through `pyrage`) and the sync folder in Google Drive for
desktop. Tests pass a fake key store, a fake cipher and a temporary folder.

The key store's entry name comes from settings (`SYNC_KEY_SERVICE`): real use and
development never share a passphrase. A passphrase is NFC-normalised wherever it is
used, so the same words typed with composed or decomposed Vietnamese accents (Unikey
settings) open the same bundles.
"""

from __future__ import annotations

import os
import socket
import sqlite3
import unicodedata
import uuid
from contextlib import closing
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Protocol

import keyring
from django.conf import settings
from django.db import connection
from django.views.decorators.debug import sensitive_variables
from pyrage import DecryptError, passphrase  # type: ignore[import-untyped]

from apps.sync.backups import parse_backup_name

KEY_ENTRY = "sync-passphrase"


def normalized(secret: str) -> str:
    return unicodedata.normalize("NFC", secret)


class KeyStore(Protocol):
    def get(self) -> str | None: ...
    def set(self, passphrase: str) -> None: ...


class CredentialManagerKeys:
    """The passphrase in Windows Credential Manager, never in a file or the database."""

    @sensitive_variables("value")
    def get(self) -> str | None:
        value: str | None = keyring.get_password(settings.SYNC_KEY_SERVICE, KEY_ENTRY)
        return value

    @sensitive_variables("passphrase")
    def set(self, passphrase: str) -> None:
        keyring.set_password(settings.SYNC_KEY_SERVICE, KEY_ENTRY, passphrase)


# The one key store; tests replace it with a fake (`apps/sync/tests/fakes.py`).
keys: KeyStore = CredentialManagerKeys()


class CannotOpen(Exception):
    """A wrong passphrase or a damaged file: nothing in the message, on purpose."""


class Cipher(Protocol):
    """Passphrase encryption; `decrypt` raises CannotOpen for a wrong passphrase or a
    damaged file."""

    def encrypt(self, data: bytes, secret: str) -> bytes: ...
    def decrypt(self, data: bytes, secret: str) -> bytes: ...


class AgeCipher:
    """age passphrase (scrypt) encryption. scrypt is slow by design (about a second per
    call), so most tests use a fast fake (`apps/sync/tests/fakes.py`)."""

    @sensitive_variables("data", "secret")
    def encrypt(self, data: bytes, secret: str) -> bytes:
        sealed: bytes = passphrase.encrypt(data, secret)
        return sealed

    @sensitive_variables("secret", "opened")
    def decrypt(self, data: bytes, secret: str) -> bytes:
        try:
            opened: bytes = passphrase.decrypt(data, secret)
        except DecryptError, ValueError, TypeError:
            raise CannotOpen from None
        return opened


# The one cipher; most tests replace it with a fake.
cipher: Cipher = AgeCipher()


@sensitive_variables("data", "secret")
def seal(data: bytes, secret: str) -> bytes:
    return cipher.encrypt(data, normalized(secret))


@sensitive_variables("secret")
def unseal(data: bytes, secret: str) -> bytes:
    return cipher.decrypt(data, normalized(secret))


FOLDER_NAME = "PV-Sync"


class SyncFolder:
    """The `PV-Sync` folder that Google Drive for desktop copies between the machines.

    The app lists names, reads files and adds new ones; it never deletes, renames over or
    rewrites a file there. A new file is written whole under a temporary name first, then
    renamed, so Drive never uploads half a bundle."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def names(self) -> list[str]:
        if not self.path.is_dir():
            return []
        return sorted(entry.name for entry in self.path.iterdir() if entry.is_file())

    def read(self, name: str) -> bytes:
        return (self.path / name).read_bytes()

    def write_new(self, name: str, data: bytes) -> None:
        """Add `name`; FileExistsError if it is already there (never replaced)."""
        self.path.mkdir(parents=True, exist_ok=True)
        target = self.path / name
        temporary = self.path / f".{name}.{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("xb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            if target.exists():
                raise FileExistsError(name)
            temporary.rename(target)  # on Windows, rename also refuses an existing name
        finally:
            temporary.unlink(missing_ok=True)  # our own temporary file, never a bundle


def sync_folder() -> SyncFolder | None:
    """The folder from settings (`PV_SYNC_DIR` in real use); None when not set."""
    base = settings.SYNC_DIR
    return None if base is None else SyncFolder(Path(base) / FOLDER_NAME)


class BackupFolder(SyncFolder):
    """The same sealed-file operations, with deletion restricted to owned backups."""

    def __init__(self, path: Path, *, machine: str) -> None:
        super().__init__(path)
        self.machine = machine

    def size(self, name: str) -> int:
        return (self.path / name).stat().st_size

    def delete(self, name: str) -> None:
        parsed = parse_backup_name(name)
        if parsed is None or parsed[0] != self.machine:
            raise ValueError("Only this machine's backup files can be pruned.")
        (self.path / name).unlink(missing_ok=True)


def backup_folder(machine: str) -> BackupFolder | None:
    base = settings.SYNC_DIR
    return None if base is None else BackupFolder(Path(base) / "PV-Backup", machine=machine)


class DatabaseCopy(Protocol):
    def copy_to(self, path: Path) -> None: ...
    def is_intact(self, path: Path) -> bool: ...


class SqliteCopy:
    def copy_to(self, path: Path) -> None:
        with connection.cursor() as cursor:
            cursor.execute("VACUUM INTO %s", [str(path)])

    def is_intact(self, path: Path) -> bool:
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
                return db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        except sqlite3.DatabaseError:
            return False


database_copy: DatabaseCopy = SqliteCopy()


def app_is_running() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", settings.APP_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def _live_database() -> Path:
    return Path(settings.DATA_DIR) / "vault.sqlite3"


type BackupOwner = tuple[str, uuid.UUID]


def offline_machine() -> BackupOwner | None:
    # Opening the live WAL can create or change shared-memory files. Read an offline
    # copy when a WAL survived shutdown so both it and the original DB stay untouched.
    live = _live_database()
    wal = live.with_name(live.name + "-wal")
    try:
        if not wal.exists():
            return _file_owner(f"{live.as_uri()}?immutable=1")
        with TemporaryDirectory(prefix="pv-identity-", dir=live.parent) as directory:
            copy = Path(directory) / live.name
            copyfile(live, copy)
            copyfile(wal, copy.with_name(wal.name))
            return _file_owner(f"{copy.as_uri()}?mode=ro")
    except OSError, sqlite3.DatabaseError, ValueError:
        return None


def _database_owner(db: sqlite3.Connection) -> BackupOwner | None:
    db.execute("PRAGMA trusted_schema=OFF")
    rows = db.execute("SELECT name, machine_id FROM sync_machine LIMIT 2").fetchall()
    if len(rows) != 1:
        return None
    name, machine_id = rows[0]
    return str(name), uuid.UUID(str(machine_id))


def _file_owner(uri: str) -> BackupOwner | None:
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return _database_owner(db)


def backup_owner(path: Path) -> BackupOwner | None:
    return _file_owner(f"{path.as_uri()}?immutable=1")


def prepare_restore(path: Path, *, machine: str) -> tuple[set[tuple[str, str]], uuid.UUID]:
    """Read the candidate's schema and clear its sessions, without opening the live DB."""
    with closing(sqlite3.connect(path)) as db, db:
        owner = _database_owner(db)
        if owner is None or owner[0] != machine:
            raise ForeignBackup
        migrations = db.execute("SELECT app, name FROM django_migrations").fetchall()
        db.execute("DELETE FROM django_session")
        return set(migrations), owner[1]


class ForeignBackup(Exception):
    """The database inside the file belongs to a different machine."""


def install_restore(path: Path, *, stamp: str) -> None:
    """Swap in the checked copy. Roll back each move if any later move fails."""
    connection.close()
    live = _live_database()
    aside = live.with_name(f"{live.name}.before-restore-{stamp}")
    paths = [
        (live.with_name(live.name + suffix), aside.with_name(aside.name + suffix))
        for suffix in ("", "-wal", "-shm")
    ]
    if any(saved.exists() for _, saved in paths):
        raise FileExistsError(aside)
    moved: list[tuple[Path, Path]] = []
    try:
        for source, saved in paths:
            if source.exists():
                source.rename(saved)
                moved.append((source, saved))
        if live.exists():
            raise FileExistsError(live)
        path.rename(live)
    except OSError:
        for source, saved in reversed(moved):
            if not source.exists():
                saved.rename(source)
        raise
