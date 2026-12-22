"""External systems behind small adapters (Pattern: Adapter; docs/modules/sync.md →
Slices 2 and 3, The key (S5a)): the key store (Windows Credential Manager through
`keyring`) holding the key ring, the cipher (age passphrase encryption through `pyrage`,
with a key as the passphrase), the key files and the sync folders in Google Drive for
desktop, and the power status that proposes a machine name. Tests pass a fake key store,
a fake cipher, a fake power status and a temporary folder.

The ring holds one key per line: the keys the app made and, on a machine set up before
S5a, an old passphrase line, kept so older files still open. Sealing takes a single key;
opening tries each line. The key store's entry name comes from settings
(`SYNC_KEY_SERVICE`): real use and development never share a ring. Every line is
NFC-normalised where it is used, so an old passphrase typed with composed or decomposed
Vietnamese accents (Unikey settings) still opens the same files.
"""

from __future__ import annotations

import ctypes
import socket
import sqlite3
import stat
import sys
import unicodedata
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from shutil import copyfile, rmtree
from tempfile import TemporaryDirectory
from typing import Protocol

import keyring
from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, connection, connections
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.views.decorators.debug import sensitive_variables
from pyrage import DecryptError, passphrase  # type: ignore[import-untyped]

from apps.sync import keys as sync_keys
from apps.sync.backups import parse_backup_name
from shared.files import write_new_file

KEY_ENTRY = "sync-passphrase"


@sensitive_variables()
def normalized(secret: str) -> str:
    return unicodedata.normalize("NFC", secret)


class KeyStore(Protocol):
    def get(self) -> str | None: ...
    def set(self, passphrase: str) -> None: ...


class KeyStoreError(Exception):
    """Could not write to the OS key store."""


class CredentialManagerKeys:
    """The key ring in Windows Credential Manager, never in the database."""

    @sensitive_variables()
    def get(self) -> str | None:
        value: str | None = keyring.get_password(settings.SYNC_KEY_SERVICE, KEY_ENTRY)
        return value

    @sensitive_variables()
    def set(self, passphrase: str) -> None:
        try:
            keyring.set_password(settings.SYNC_KEY_SERVICE, KEY_ENTRY, passphrase)
        except Exception:
            # Each keyring backend raises its own error type (e.g. pywintypes.error on Windows).
            raise KeyStoreError from None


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

    @sensitive_variables()
    def encrypt(self, data: bytes, secret: str) -> bytes:
        sealed: bytes = passphrase.encrypt(data, secret)
        return sealed

    @sensitive_variables()
    def decrypt(self, data: bytes, secret: str) -> bytes:
        try:
            opened: bytes = passphrase.decrypt(data, secret)
        except DecryptError, ValueError, TypeError:
            raise CannotOpen from None
        return opened


# The one cipher; most tests replace it with a fake.
cipher: Cipher = AgeCipher()


@sensitive_variables()
def seal(data: bytes, secret: str) -> bytes:
    if "\n" in secret or "\r" in secret:
        raise ValueError("Sealing requires a single key.")
    return cipher.encrypt(data, normalized(secret))


@sensitive_variables()
def unseal(data: bytes, secret: str) -> bytes:
    for line in sync_keys.ring_lines(secret):
        try:
            return cipher.decrypt(data, normalized(line))
        except CannotOpen:
            continue
    raise CannotOpen


FOLDER_NAME = "PV-Sync"
BACKUP_FOLDER_NAME = "PV-Backup"
MEDIA_FOLDER_NAME = "PV-Media"
_DATA_FOLDERS = (FOLDER_NAME, BACKUP_FOLDER_NAME, MEDIA_FOLDER_NAME)


def sync_base_dir() -> Path | None:
    """The sync base folder from settings (`SYNC_DIR`), or None when not set."""
    base = settings.SYNC_DIR
    return None if base is None else Path(base)


@sensitive_variables()
def _is_key_file_name(name: str) -> bool:
    return name.startswith(sync_keys.KEY_FILE_PREFIX) and name.endswith(sync_keys.KEY_FILE_SUFFIX)


@sensitive_variables()
def key_file_texts(base: Path) -> list[str]:
    """Read every readable `PV-Chia-khoa*.txt` file in `base`."""
    try:
        entries = sorted(base.iterdir(), key=lambda entry: entry.name)
    except FileNotFoundError:
        return []
    texts: list[str] = []
    for path in entries:
        if not _is_key_file_name(path.name):
            continue
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                continue
            text = path.read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            continue
        texts.append(text)
    return texts


@sensitive_variables()
def _file_holds_key(path: Path, key: str) -> bool:
    try:
        content = path.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return False
    return key in sync_keys.keys_in_file(content)


@sensitive_variables()
def write_key_file(base: Path, name: str, text: str) -> Path:
    """Write a key file without replacing an existing one; use the long name on clash."""
    found = sync_keys.keys_in_file(text)
    if len(found) != 1:
        raise ValueError("Key file text must contain exactly one generated key.")
    key = found[0]
    data = text.encode("utf-8")
    target = base / name
    try:
        write_new_file(target, data)
    except FileExistsError:
        if not _file_holds_key(target, key):
            long_name = sync_keys.key_file_name(key, long=True)
            if long_name == name:
                raise
            target = base / long_name
            try:
                write_new_file(target, data)
            except FileExistsError:
                if not _file_holds_key(target, key):
                    raise
    if not _file_holds_key(target, key):
        raise OSError("Key file read-back check failed.")
    return target


@sensitive_variables()
def has_sync_data(base: Path) -> bool:
    """Whether any data exists under PV-Sync/PV-Backup/PV-Media or any key-named file in `base`.

    Only FileNotFoundError means absent; every other OSError surfaces.
    """
    try:
        base_entries = list(base.iterdir())
    except FileNotFoundError:
        return False
    for entry in base_entries:
        if _is_key_file_name(entry.name) and not stat.S_ISDIR(entry.stat().st_mode):
            return True
    for folder_name in _DATA_FOLDERS:
        root = base / folder_name
        try:
            root_mode = root.stat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(root_mode):
            return True
        stack = [root]
        while stack:
            current = stack.pop()
            for entry in current.iterdir():
                if stat.S_ISDIR(entry.stat().st_mode):
                    stack.append(entry)
                else:
                    return True
    return False


def battery_flag_has_battery(flag: int) -> bool:
    """Windows SYSTEM_POWER_STATUS.BatteryFlag: 128 (no battery) or 255 (unknown) -> False."""
    return flag not in (128, 255)


class PowerStatus(Protocol):
    def has_battery(self) -> bool: ...


class _SystemPowerStatus(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class WindowsPowerStatus:
    """Detect laptop vs desktop through Win32 GetSystemPowerStatus."""

    def has_battery(self) -> bool:
        if sys.platform != "win32":
            return False
        status = _SystemPowerStatus()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return False
        return battery_flag_has_battery(int(status.BatteryFlag))


# The one power-status adapter; tests replace it with a fake (`apps/sync/tests/fakes.py`).
power: PowerStatus = WindowsPowerStatus()


def _is_regular(entry: Path) -> bool:
    """Whether `entry` is a regular file; one gone since the listing is not. Any other
    read error surfaces."""
    try:
        return stat.S_ISREG(entry.stat().st_mode)
    except FileNotFoundError:
        return False


class SyncFolder:
    """The `PV-Sync` folder that Google Drive for desktop copies between the machines.

    The app lists names, reads files and adds new ones; it never deletes, renames over or
    rewrites a file there. A new file is written whole under a temporary name first, then
    renamed, so Drive never uploads half a bundle."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def names(self) -> list[str]:
        """The regular files here. Only FileNotFoundError means empty: any other read
        error surfaces, so a folder Drive cannot read for a moment never looks empty."""
        return sorted(entry.name for entry in self._entries() if _is_regular(entry))

    def readable_names(self) -> list[str]:
        """The regular files here whose metadata can be read, skipping the others; a
        folder that cannot be listed still raises. Only for the best-effort read-ahead of
        hides when sync stops: one file Drive cannot read for a moment must not keep
        every other machine's hides from applying. Everything else uses the strict
        `names()`."""
        found: list[str] = []
        for entry in self._entries():
            try:
                if _is_regular(entry):
                    found.append(entry.name)
            except OSError:
                continue
        return sorted(found)

    def _entries(self) -> list[Path]:
        try:
            return list(self.path.iterdir())
        except FileNotFoundError:
            return []

    def read(self, name: str) -> bytes:
        return (self.path / name).read_bytes()

    def write_new(self, name: str, data: bytes) -> None:
        """Add `name`; FileExistsError if it is already there (never replaced)."""
        write_new_file(self.path / name, data)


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
            raise ValueError("Only this machine's backup files can be removed.")
        (self.path / name).unlink(missing_ok=True)


def backup_folder(machine: str) -> BackupFolder | None:
    base = settings.SYNC_DIR
    return None if base is None else BackupFolder(Path(base) / BACKUP_FOLDER_NAME, machine=machine)


BACKUP_TEMP_PREFIX = "pv-backup-"
RESTORE_TEMP_PREFIX = "pv-restore-"
_IDENTITY_TEMP_PREFIX = "pv-identity-"
_STAGING_PREFIXES = (BACKUP_TEMP_PREFIX, RESTORE_TEMP_PREFIX, _IDENTITY_TEMP_PREFIX)


def clear_backup_staging(*, now: datetime) -> None:
    """Remove stale staging directories, leaving recent copies for active operations."""
    data_dir = Path(settings.DATA_DIR)
    if not data_dir.is_dir():
        return
    cutoff = (now - timedelta(hours=1)).timestamp()
    for path in data_dir.iterdir():
        if not path.name.startswith(_STAGING_PREFIXES):
            continue
        try:
            entry = path.lstat()
            if stat.S_ISDIR(entry.st_mode) and entry.st_mtime <= cutoff:
                rmtree(path)
        except FileNotFoundError:
            continue  # another process can finish or sweep the same directory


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


@dataclass(frozen=True)
class OfflineMachine:
    owner: BackupOwner
    sequence: int
    outgoing: tuple[int, bytes] | None = field(default=None, repr=False)


def offline_machine() -> OfflineMachine | None:
    # Opening the live WAL can create or change shared-memory files. Read an offline
    # copy when a WAL survived shutdown so both it and the original DB stay untouched.
    live = _live_database()
    wal = live.with_name(live.name + "-wal")
    try:
        if not wal.exists():
            return _offline_machine(f"{live.as_uri()}?immutable=1")
        with TemporaryDirectory(prefix=_IDENTITY_TEMP_PREFIX, dir=live.parent) as directory:
            copy = Path(directory) / live.name
            copyfile(live, copy)
            copyfile(wal, copy.with_name(wal.name))
            return _offline_machine(f"{copy.as_uri()}?mode=ro")
    except OSError, sqlite3.DatabaseError, ValueError:
        return None


def _offline_machine(uri: str) -> OfflineMachine | None:
    with closing(sqlite3.connect(uri, uri=True)) as db:
        owner = _database_owner(db)
        if owner is None:
            return None
        columns = {column[1] for column in db.execute("PRAGMA table_info(sync_machine)")}
        sent = (
            int(db.execute("SELECT sequence FROM sync_machine").fetchone()[0])
            if "sequence" in columns
            else 0
        )
        received = 0
        if db.execute("PRAGMA table_info(sync_receivedbundle)").fetchone() is not None:
            received = int(
                db.execute(
                    "SELECT COALESCE(MAX(sequence), 0) FROM sync_receivedbundle WHERE machine = ?",
                    [owner[0]],
                ).fetchone()[0]
            )
        return OfflineMachine(owner, max(sent, received), _outgoing_row(db))


def _outgoing_row(db: sqlite3.Connection) -> tuple[int, bytes] | None:
    if db.execute("PRAGMA table_info(sync_outgoingbundle)").fetchone() is None:
        return None
    row = db.execute(
        "SELECT sequence, data FROM sync_outgoingbundle ORDER BY sequence LIMIT 1"
    ).fetchone()
    return None if row is None else (int(row[0]), bytes(row[1]))


def offline_outgoing(path: Path) -> tuple[int, bytes] | None:
    """Read the single waiting OutgoingBundle row of an offline SQLite file, if any."""
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return _outgoing_row(db)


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


@contextmanager
def restore_connection(path: Path) -> Iterator[None]:
    """Route this thread's ORM calls to the staging copy."""
    original = connections[DEFAULT_DB_ALIAS]
    config = {
        **original.settings_dict,
        "NAME": str(path),
        # Install the standalone file after closing it, with no WAL to carry over.
        "OPTIONS": {
            **original.settings_dict["OPTIONS"],
            "init_command": "PRAGMA journal_mode=DELETE;",
        },
    }
    candidate = DatabaseWrapper(config, alias=DEFAULT_DB_ALIAS)
    connections[DEFAULT_DB_ALIAS] = candidate
    try:
        yield
    finally:
        connections[DEFAULT_DB_ALIAS] = original
        candidate.close()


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
