"""External systems behind small adapters (Pattern: Adapter; docs/modules/sync.md →
Slices 2 and 3, The key (S5a)): the key store (Windows Credential Manager through
`keyring`) holding the key ring, the cipher (age passphrase encryption through `pyrage`,
with a key as the passphrase), the key files and the sync folders in Google Drive for
desktop, the finder of Google Drive's folder (Turning on from the page (S5b)), the power
status that proposes a machine name, the database files, the lock that lets one program at a
time use them, the end of this process (Restore from the app (S8)) and the child process that
reads a backup (Looking into a backup (S9a)). Tests pass a fake key store, a fake cipher, a fake
finder, a fake power status, a fake end, a fake reader and a temporary folder.

The ring holds one key per line: the keys the app made and, on a machine set up before
S5a, an old passphrase line, kept so older files still open. Sealing takes a single key;
opening tries each line. The key store's entry name comes from settings
(`SYNC_KEY_SERVICE`): real use and development never share a ring. Every line is
NFC-normalised where it is used, so an old passphrase typed with composed or decomposed
Vietnamese accents (Unikey settings) still opens the same files.
"""

from __future__ import annotations

import ctypes
import logging
import msvcrt
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from shutil import copyfile, rmtree
from tempfile import TemporaryDirectory
from typing import Protocol, TypeGuard

import keyring
from django.conf import settings
from django.db import DEFAULT_DB_ALIAS, connection, connections
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.db.migrations.loader import MigrationLoader
from django.views.decorators.debug import sensitive_variables
from pyrage import DecryptError, passphrase  # type: ignore[import-untyped]

from apps.sync import keys as sync_keys
from apps.sync.backups import MACHINE_NAME_PATTERN, parse_backup_name
from apps.sync.errors import MachineBusy
from shared.background import hold_background_work
from shared.files import write_new_file
from shared.sqlite_errors import is_damage
from shared.sync_folder import (
    folders_overlap,
    is_same_or_inside,
    read_sync_folder,
    write_sync_folder,
)

logger = logging.getLogger("sync.adapters")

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
    damaged file, and MachineBusy when this machine was too busy to tell."""

    def encrypt(self, data: bytes, secret: str) -> bytes: ...
    def decrypt(self, data: bytes, secret: str) -> bytes: ...


# How age starts its refusal of a file that looks too slow to open here. `DecryptError` has no
# kinds, so only this text tells it from a wrong key.
_TOO_SLOW = "Excessive work parameter for passphrase."
_WORK_FACTOR = re.compile(rb"age-encryption\.org/v1\n-> scrypt [A-Za-z0-9+/]+ ([0-9]{1,3})\n")
# age seals for about 1 s of work, a factor of 20 here; opening one of 22 already takes 4 GiB.
MAX_WORK_FACTOR = 22
BUSY_WAIT_SECONDS = 0.1
BUSY_SECONDS = 60
BUSY_PAUSE_SECONDS = 10  # this soon after giving up, an opening is tried only once


def _is_busy_refusal(error: DecryptError, data: bytes) -> bool:
    """Whether age refused `data` only because this machine is slow now. A damaged factor gets the
    same refusal, and would for ever."""
    header = _WORK_FACTOR.match(data)
    return (
        str(error).startswith(_TOO_SLOW)
        and header is not None
        and int(header[1]) <= MAX_WORK_FACTOR
    )


class AgeCipher:
    """age passphrase (scrypt) encryption. scrypt is slow by design (about a second per
    call), so most tests use a fast fake (`apps/sync/tests/fakes.py`).

    At each opening age times a tiny scrypt and refuses a file that would take much longer here
    than it should. A busy moment is enough for that, so this one refusal is tried again: for a
    minute in all, not for each file, since a page may open fifty."""

    def __init__(self) -> None:
        # No lock: one assignment is whole, and a race costs at most a wait too many or too few.
        self._gave_up_at: float | None = None

    @sensitive_variables()
    def encrypt(self, data: bytes, secret: str) -> bytes:
        sealed: bytes = passphrase.encrypt(data, secret)
        return sealed

    @sensitive_variables()
    def decrypt(self, data: bytes, secret: str) -> bytes:
        started, gave_up_at = time.monotonic(), self._gave_up_at
        has_just_given_up = gave_up_at is not None and started - gave_up_at < BUSY_PAUSE_SECONDS
        patience = 0 if has_just_given_up else BUSY_SECONDS
        while True:
            try:
                opened: bytes = passphrase.decrypt(data, secret)
            except DecryptError as error:
                if not _is_busy_refusal(error, data):
                    raise CannotOpen from None
            except ValueError, TypeError:
                raise CannotOpen from None
            else:
                self._gave_up_at = None
                return opened
            now = time.monotonic()
            if now - started >= patience:
                self._gave_up_at = now
                raise MachineBusy
            time.sleep(BUSY_WAIT_SECONDS)


# The one cipher; most tests replace it with a fake.
cipher: Cipher = AgeCipher()


@sensitive_variables()
def seal(data: bytes, secret: str) -> bytes:
    if "\n" in secret or "\r" in secret:
        raise ValueError("Sealing requires a single key.")
    return cipher.encrypt(data, normalized(secret))


@sensitive_variables()
def unseal(data: bytes, secret: str) -> bytes:
    """Open with the first key that does. `MachineBusy` surfaces: this key may be the right one, so
    going on to the next could end in a false `CannotOpen`."""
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


def chosen_base_dir() -> Path | None:
    """The sync base folder: the fixed one (`SYNC_DIR`, development and tests), else the one
    this computer keeps; None when none was chosen. It may be gone."""
    if settings.SYNC_DIR is not None:
        return Path(settings.SYNC_DIR)
    return read_sync_folder(Path(settings.DATA_DIR))


class ForbiddenPlace(StrEnum):
    DATA = "data"  # unsealed data would go to Google Drive
    VAULT = "vault"  # the app only reads the Obsidian vault
    OUTSIDE_STAND_IN = "outside-stand-in"  # a try run could reach the owner's real folders


def forbidden_place(folder: Path) -> ForbiddenPlace | None:
    """The place `folder` lies in where the app must never keep the sync data, if any."""
    if folders_overlap(folder, Path(settings.DATA_DIR)):
        return ForbiddenPlace.DATA
    stand_in = settings.STAND_IN_DRIVE
    if stand_in is not None and not is_same_or_inside(folder, stand_in):
        return ForbiddenPlace.OUTSIDE_STAND_IN
    if settings.IDEAVERSE_DIR is not None and is_same_or_inside(folder, settings.IDEAVERSE_DIR):
        return ForbiddenPlace.VAULT
    return None


class FolderForbidden(OSError):
    """The kept folder now lies in a forbidden place: to its users, a folder that fails."""


def require_kept_base(base: Path) -> None:
    """Refuse `base` when it is the app's own choice and must not be used now. Gone:
    `FileNotFoundError`; only turning on or changing the folder makes it, or a moved Drive
    would leave the app writing to a place nobody syncs. `FolderForbidden`: it was fine when
    chosen, but the vault moved or `sync-folder.txt` was edited."""
    if settings.SYNC_DIR is not None:
        return
    if forbidden_place(base) is not None:
        raise FolderForbidden("The sync folder lies in a forbidden place.")
    if not base.is_dir():
        raise FileNotFoundError("The sync folder is gone.")


def sync_base_dir() -> Path | None:
    """The sync base folder to use now, or None when none was chosen; `OSError` when it is
    gone, forbidden or cannot be known."""
    base = chosen_base_dir()
    if base is not None:
        require_kept_base(base)
    return base


def keep_base_dir(folder: Path) -> None:
    """Remember the chosen folder on this computer; a fixed `SYNC_DIR` needs no memory."""
    if settings.SYNC_DIR is None:
        write_sync_folder(Path(settings.DATA_DIR), folder)


# Google Drive for desktop names its folder in the language of the account.
_DRIVE_NAMES = ("My Drive", "Drive của tôi")
PROPOSED_FOLDER_NAME = "PersonalVault"
# GetDriveTypeW: a dead network drive can hang for seconds, a CD holds no sync folder.
_DRIVE_REMOTE, _DRIVE_CDROM = 4, 5


def _is_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.stat().st_mode)
    except OSError:
        return False  # a drive that fails to answer is skipped


def local_drives(roots: Iterable[str], kind_of: Callable[[str], int]) -> list[Path]:
    """The drives worth looking at, by letter: neither network nor CD."""
    return [Path(r) for r in sorted(roots) if kind_of(r) not in (_DRIVE_REMOTE, _DRIVE_CDROM)]


def drive_candidates(drives: Iterable[Path], home: Path) -> list[Path]:
    """The folder to propose in each Google Drive found, by name, on `drives` and in `home`
    (mirror mode). One that already exists comes first."""
    found = [
        root / name / PROPOSED_FOLDER_NAME
        for root in (*drives, home)
        for name in _DRIVE_NAMES
        if _is_dir(root / name)
    ]
    return sorted(found, key=lambda proposed: not _is_dir(proposed))


class DriveFinder(Protocol):
    def candidates(self) -> list[Path]: ...


class WindowsDriveFinder:
    """Look for Google Drive's folder by its name; makes nothing."""

    def candidates(self) -> list[Path]:
        if settings.STAND_IN_DRIVE is not None:  # a try run: no real drive, no home folder
            return drive_candidates([], settings.STAND_IN_DRIVE)
        if sys.platform != "win32":
            return drive_candidates([], Path.home())
        try:
            roots = os.listdrives()
        except OSError:
            roots = []  # the home folder can still hold it
        drives = local_drives(roots, ctypes.windll.kernel32.GetDriveTypeW)
        return drive_candidates(drives, Path.home())


# The one finder; every test gets one that finds nothing (`backend/conftest.py`).
drive_finder: DriveFinder = WindowsDriveFinder()


@sensitive_variables()
def _is_key_file_name(name: str) -> bool:
    return name.startswith(sync_keys.KEY_FILE_PREFIX) and name.endswith(sync_keys.KEY_FILE_SUFFIX)


@sensitive_variables()
def read_key_files(base: Path) -> tuple[list[str], bool]:
    """The text of every readable `PV-Chia-khoa*.txt` file in `base`, and whether that was all
    of them: Drive may list a file it cannot download yet."""
    try:
        entries = sorted(base.iterdir(), key=lambda entry: entry.name)
    except FileNotFoundError:
        return [], True
    texts: list[str] = []
    is_complete = True
    for path in entries:
        if not _is_key_file_name(path.name):
            continue
        try:
            if stat.S_ISREG(path.stat().st_mode):
                texts.append(path.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            continue  # read, but it holds no key
        except OSError:
            is_complete = False
    return texts, is_complete


@sensitive_variables()
def key_file_texts(base: Path) -> list[str]:
    """Read every readable `PV-Chia-khoa*.txt` file in `base`."""
    return read_key_files(base)[0]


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
        write_new_file(target, data, base=base)
    except FileExistsError:
        if not _file_holds_key(target, key):
            long_name = sync_keys.key_file_name(key, long=True)
            if long_name == name:
                raise
            target = base / long_name
            try:
                write_new_file(target, data, base=base)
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

    def _entries(self) -> list[Path]:
        try:
            return list(self.path.iterdir())
        except FileNotFoundError:
            pass
        # Empty only when the folder above can be listed: one that cannot may well hold it.
        with suppress(FileNotFoundError):
            next(self.path.parent.iterdir(), None)
        return []

    def size(self, name: str) -> int:
        return (self.path / name).stat().st_size

    def read(self, name: str) -> bytes:
        return (self.path / name).read_bytes()

    def write_new(self, name: str, data: bytes) -> None:
        """Add `name`; FileExistsError if it is already there (never replaced)."""
        base = self.path.parent
        require_kept_base(base)  # it may have gone while the data was sealed
        write_new_file(self.path / name, data, base=base)


def sync_folder() -> SyncFolder | None:
    """`PV-Sync` in the sync base folder; None when none was chosen, `OSError` when gone."""
    base = sync_base_dir()
    return None if base is None else SyncFolder(base / FOLDER_NAME)


class BackupFolder(SyncFolder):
    """The same sealed-file operations, with deletion restricted to owned backups."""

    def __init__(self, path: Path, *, machine: str) -> None:
        super().__init__(path)
        self.machine = machine

    def delete(self, name: str) -> None:
        parsed = parse_backup_name(name)
        if parsed is None or parsed[0] != self.machine:
            raise ValueError("Only this machine's backup files can be removed.")
        (self.path / name).unlink(missing_ok=True)


def backup_folder(machine: str) -> BackupFolder | None:
    base = sync_base_dir()
    return None if base is None else BackupFolder(base / BACKUP_FOLDER_NAME, machine=machine)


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


class AppLock:
    """One program at a time uses the data: the app, or a restore. Windows keeps the lock on
    `app.lock` in the data dir for this process and frees it however the process ends; the
    file holds nothing and is never deleted. A process that holds the lock may take it again."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._file: int | None = None
        self._holders = 0

    def take(self) -> bool:
        """False while another process holds it; `OSError` when its file cannot be opened."""
        with self._guard:
            if self._file is None:
                self._file = _open_locked(Path(settings.DATA_DIR) / "app.lock")
            if self._file is None:
                return False
            self._holders += 1
            return True

    def release(self) -> None:
        with self._guard:
            self._holders -= 1
            if self._holders or self._file is None:
                return
            file, self._file = self._file, None
            try:
                msvcrt.locking(file, msvcrt.LK_UNLCK, 1)  # closing alone may free it later
            finally:
                os.close(file)


def _open_locked(path: Path) -> int | None:
    file = os.open(path, os.O_RDWR | os.O_CREAT)
    try:
        msvcrt.locking(file, msvcrt.LK_NBLCK, 1)
    except PermissionError:  # how Windows says that another process holds it
        os.close(file)
        return None
    except OSError:
        os.close(file)
        raise
    return file


app_lock = AppLock()


class ProcessEnd(Protocol):
    def end(self, code: int, *, after: float) -> None:
        """End this process with `code`, `after` that many seconds."""
        ...


class ThisProcess:
    def end(self, code: int, *, after: float) -> None:
        time.sleep(after)
        # At once, from any thread, without waiting for the others: `sys.exit` would only end
        # the thread that calls it.
        os._exit(code)


# The one way out; every test gets one that ends nothing (`backend/conftest.py`).
process_end: ProcessEnd = ThisProcess()


def _live_database() -> Path:
    return Path(settings.DATA_DIR) / "vault.sqlite3"


type BackupOwner = tuple[str, uuid.UUID]


@dataclass(frozen=True)
class OfflineMachine:
    owner: BackupOwner
    sequence: int  # the highest own bundle number that can still be read
    outgoing: tuple[int, bytes] | None = field(default=None, repr=False)
    is_outgoing_damaged: bool = False  # a bundle waits, or may wait, but it cannot be read
    waiting_number: int = 0  # of the waiting bundle, damaged or not; 0: none, or not known
    is_waiting_number_read: bool = False  # False: a guess, the last number sent


class NoMachine(StrEnum):
    """Why the live database names no machine."""

    NONE = "none"  # no file, or no machine in it
    DAMAGED = "damaged"
    LOCKED = "locked"  # another program holds it, or nobody can tell: never called damaged


def has_live_database() -> bool:
    return _is_there(_live_database())


@contextmanager
def offline_database() -> Iterator[sqlite3.Connection | None]:
    """The live database, open without Django and without changing a byte; None with no file.
    An `OSError` or `sqlite3.Error` surfaces."""
    live = _live_database()
    has_live = _can_open(live)
    _can_open(live.with_name(live.name + "-shm"))  # held by another program: surfaces
    logs = [live.with_name(live.name + suffix) for suffix in ("-journal", "-wal")]
    logs = [log for log in logs if _can_open(log)]
    if not has_live:
        yield None
    elif not logs:
        with _offline_connection(f"{live.as_uri()}?immutable=1") as db:
            yield db
    else:
        # The app was cut off: rows are still only in the `-wal`, or the file holds half a write
        # that the `-journal` takes back. SQLite writes to do either, so it gets a copy. An
        # antivirus may still read the copy at the end: what stays goes at a later start.
        with TemporaryDirectory(
            prefix=_IDENTITY_TEMP_PREFIX, dir=live.parent, ignore_cleanup_errors=True
        ) as directory:
            copy = Path(directory) / live.name
            for path in (live, *logs):
                copyfile(path, copy.with_name(path.name))
            with _offline_connection(f"{copy.as_uri()}?mode=rw") as db:
                yield db


@contextmanager
def _offline_connection(uri: str) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        # Damaged text never raises: whoever reads it checks it.
        db.text_factory = lambda raw: raw.decode("utf-8", "replace")
        yield db


class LiveDatabase(StrEnum):
    """What lies in the place of the live database."""

    NONE = "none"  # no file, or no table in it
    WHOLE = "whole"
    DAMAGED = "damaged"
    LOCKED = "locked"  # another program holds it, or nobody can tell: never called damaged


def live_database() -> LiveDatabase:
    """Look at the whole live database (`offline_database`); it may take seconds."""
    try:
        with offline_database() as db:
            if db is None or not _has_table(db):
                return LiveDatabase.NONE
            is_whole = db.execute("PRAGMA quick_check(1)").fetchall() == [("ok",)]
            return LiveDatabase.WHOLE if is_whole else LiveDatabase.DAMAGED
    except OSError:
        return LiveDatabase.LOCKED
    except sqlite3.Error as error:
        return LiveDatabase.DAMAGED if is_damage(error) else LiveDatabase.LOCKED


def _has_table(db: sqlite3.Connection) -> bool:
    query = "SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1"
    return db.execute(query).fetchone() is not None


def offline_machine() -> OfflineMachine | NoMachine:
    """The machine of the live database (`offline_database`)."""
    try:
        with offline_database() as db:
            return NoMachine.NONE if db is None else _offline_machine(db)
    except OSError:
        return NoMachine.LOCKED
    except sqlite3.Error as error:
        return NoMachine.DAMAGED if is_damage(error) else NoMachine.LOCKED


def _can_open(path: Path) -> bool:
    """False when there is no such file; any other `OSError` surfaces (`Path.exists` hides it)."""
    try:
        with path.open("rb", buffering=0):
            return True
    except FileNotFoundError:
        return False


def _offline_machine(db: sqlite3.Connection) -> OfflineMachine | NoMachine:
    if not _columns(db, "sync_machine"):
        return NoMachine.NONE
    # First and on its own: damage in any other table must not hide the machine.
    rows = _machine_rows(db)
    if not rows:
        return NoMachine.NONE
    owner = _valid_owner(rows)
    if owner is None:
        return NoMachine.DAMAGED
    sent, waiting = _sent_numbers(db), _waiting_numbers(db)
    outgoing, is_outgoing_damaged = _outgoing_row(db, numbers=waiting)
    waiting_number = 0
    if outgoing is not None:
        waiting_number = outgoing[0]
    elif is_outgoing_damaged:  # a push records its number and the bundle together
        waiting_number = max(waiting or sent, default=0)
    return OfflineMachine(
        owner,
        sequence=max([*sent, *waiting, *_received_numbers(db, owner[0])], default=0),
        outgoing=outgoing,
        is_outgoing_damaged=is_outgoing_damaged,
        waiting_number=waiting_number,
        is_waiting_number_read=bool(waiting),
    )


def _valid_owner(rows: list[tuple[object, object]]) -> BackupOwner | None:
    if len(rows) != 1:
        return None
    name, machine_id = rows[0]
    if not isinstance(name, str) or re.fullmatch(MACHINE_NAME_PATTERN, name) is None:
        return None
    try:
        return name, uuid.UUID(str(machine_id))
    except ValueError:
        return None


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    """Empty when the database, older than the table, has none."""
    return {row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", [table])}


# Real ones are counters, or seconds since 2026 after a restore (transfer.py).
_MAX_BUNDLE_NUMBER = 2**31 - 1


def _is_bundle_number(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and 1 <= value <= _MAX_BUNDLE_NUMBER


def _readable_numbers(
    db: sqlite3.Connection, *queries: str, values: Sequence[str] = ()
) -> list[int]:
    """Every number that can still be read. A damaged page ends a query, and an index or a
    table that missed a write lacks a row without any error, so every side is asked: the
    index and the table, from the end and from the start."""
    found: list[int] = []
    for query in queries:
        try:
            for (number,) in db.execute(query, values):
                if _is_bundle_number(number):
                    found.append(number)
        except sqlite3.Error as error:
            if not is_damage(error):
                raise
    return found


def _sent_numbers(db: sqlite3.Connection) -> list[int]:
    if "sequence" not in _columns(db, "sync_machine"):
        return []
    return _readable_numbers(db, "SELECT sequence FROM sync_machine")


def _received_numbers(db: sqlite3.Connection, machine: str) -> list[int]:
    if not _columns(db, "sync_receivedbundle"):
        return []
    return _readable_numbers(
        db,
        "SELECT sequence FROM sync_receivedbundle WHERE machine = ? ORDER BY sequence DESC",
        "SELECT sequence FROM sync_receivedbundle WHERE machine = ? ORDER BY sequence",
        "SELECT sequence FROM sync_receivedbundle NOT INDEXED WHERE machine = ? "
        "ORDER BY rowid DESC",
        "SELECT sequence FROM sync_receivedbundle NOT INDEXED WHERE machine = ? ORDER BY rowid",
        values=[machine],
    )


def _waiting_numbers(db: sqlite3.Connection) -> list[int]:
    if not _columns(db, "sync_outgoingbundle"):
        return []
    return _readable_numbers(
        db,
        "SELECT sequence FROM sync_outgoingbundle ORDER BY sequence",
        "SELECT sequence FROM sync_outgoingbundle NOT INDEXED",
    )


def _outgoing_row(
    db: sqlite3.Connection, *, numbers: list[int]
) -> tuple[tuple[int, bytes] | None, bool]:
    """The one waiting bundle, if any, and whether one is or may be there that cannot be read.
    Read from the table itself: a damaged index must not hide it. `numbers` are those found
    anywhere."""
    if not _columns(db, "sync_outgoingbundle"):
        return None, False
    try:
        row = db.execute(
            "SELECT sequence, data FROM sync_outgoingbundle NOT INDEXED LIMIT 1"
        ).fetchone()
    except sqlite3.Error as error:
        if not is_damage(error):
            raise
        # The table is nearly always empty, and then a whole index says so.
        return None, bool(numbers) or not _is_waiting_index_empty(db)
    if row is None:
        return None, bool(numbers)  # the index still names one
    sequence, data = row
    if not _is_bundle_number(sequence) or not isinstance(data, bytes):
        return None, True
    return (sequence, data), False


def _is_waiting_index_empty(db: sqlite3.Connection) -> bool:
    """Read to its end and without a row, whatever number that would have; False when damaged."""
    query = "SELECT sequence FROM sync_outgoingbundle ORDER BY sequence LIMIT 1"
    try:
        return db.execute(query).fetchone() is None
    except sqlite3.Error as error:
        if not is_damage(error):
            raise
        return False


def may_hold_waiting_bundle(db: sqlite3.Connection) -> bool:
    """Whether a database that Django does not open holds, or may hold, a bundle not delivered."""
    row, is_damaged = _outgoing_row(db, numbers=_waiting_numbers(db))
    return row is not None or is_damaged


def _machine_rows(db: sqlite3.Connection) -> list[tuple[object, object]]:
    return db.execute("SELECT name, machine_id FROM sync_machine LIMIT 2").fetchall()


def _database_owner(db: sqlite3.Connection) -> BackupOwner | None:
    db.execute("PRAGMA trusted_schema=OFF")
    rows = _machine_rows(db)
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


def migrations_here() -> set[tuple[str, str]]:
    return set(MigrationLoader(None).disk_migrations)


def is_from_newer_app(applied: Iterable[tuple[str, str]]) -> bool:
    """Whether a database with these migrations was used by a newer app: one of them, of any app,
    is not here. A whole app may be new, so an unknown one counts too."""
    return not migrations_here().issuperset(applied)


class BackupReader(Protocol):
    def read(self, data: bytes) -> bytes:
        """What `backup_copy.read_copy` answers for the database `data`; `BackupNotRead` when
        there is no answer."""
        ...


class BackupNotRead(Exception):
    """No answer: too slow, or failed. It never says why, since that may hold private text."""


_BACKEND = Path(__file__).resolve().parents[2]
# What Windows and Python need of ours. Never `PV_…`, or where the owner's folders are.
_CHILD_NEEDS = ("SYSTEMROOT", "TEMP", "TMP")


@dataclass(frozen=True)
class ChildProcessReader:
    """Reads a backup in a process of its own, so that neither the database in use nor any file
    ever meets the unsealed copy: it goes in and comes out through pipes."""

    program: Path = _BACKEND / "manage.py"
    time_limit: timedelta = timedelta(minutes=2)

    @sensitive_variables()
    def read(self, data: bytes) -> bytes:
        try:
            child = subprocess.run(  # noqa: S603 - our own program, and no shell
                [sys.executable, str(self.program), "read_backup_copy"],
                env=self._environment(),
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=self.time_limit.total_seconds(),
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:  # the latter holds the output
            raise BackupNotRead from None
        if child.returncode != 0:
            raise BackupNotRead
        return child.stdout

    @staticmethod
    def _environment() -> dict[str, str]:
        ours = {name: os.environ[name] for name in _CHILD_NEEDS if name in os.environ}
        return ours | {
            "DJANGO_SETTINGS_MODULE": "config.settings.backup_copy",
            "PYTHONUTF8": "1",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        }


backup_reader: BackupReader = ChildProcessReader()


@contextmanager
def restore_connection(path: Path) -> Iterator[None]:
    """Route this thread's ORM calls to the staging copy. No write there may start another
    thread: its own connection would be the live database."""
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
        with hold_background_work():
            yield
    finally:
        connections[DEFAULT_DB_ALIAS] = original
        candidate.close()


# Beside the database while a restore swaps the files; it holds the stamp of the old ones.
RESTORE_MARKER_FILENAME = "vault.sqlite3.restoring"


def _restore_marker() -> Path:
    return _live_database().with_name(RESTORE_MARKER_FILENAME)


def _swap_paths(stamp: str) -> list[tuple[Path, Path]]:
    """The files of the live database, itself first, and where a restore sets each aside."""
    live = _live_database()
    aside = live.with_name(f"{live.name}.before-restore-{stamp}")
    return [
        (live.with_name(live.name + suffix), aside.with_name(aside.name + suffix))
        for suffix in ("", "-journal", "-wal", "-shm")
    ]


def install_restore(path: Path, *, stamp: str) -> None:
    """Swap in the checked copy. Roll back every move if a later one fails; when the process
    is cut off instead, the marker tells `finish_cut_off_restore` what to do."""
    connection.close()
    live = _live_database()
    paths = _swap_paths(stamp)
    if any(_is_there(saved) for _, saved in paths):
        raise FileExistsError(paths[0][1])
    with path.open("r+b") as copy:
        os.fsync(copy.fileno())  # once in place it counts as whole, also after a power cut
    marker = _restore_marker()
    # Never over an older marker: only that one says where the files of its restore are.
    write_new_file(marker, stamp.encode(), base=marker.parent)
    try:
        for source, saved in paths:
            # Only a file that is not there is skipped: SQLite would replay an old -wal or
            # -journal left beside the new database.
            with suppress(FileNotFoundError):
                source.rename(saved)
        if _is_there(live):
            raise FileExistsError(live)
        path.rename(live)
    except OSError:
        with suppress(OSError):  # the marker stays then; the first error is raised
            _put_back(paths)
            marker.unlink()
        raise
    try:
        marker.unlink()
    except OSError as error:  # harmless: the database is there, so the next look removes it
        logger.warning("the restore marker could not be removed (%s)", type(error).__name__)


def _put_back(paths: list[tuple[Path, Path]]) -> None:
    """Undo the moves, stopping at the first that fails. The database goes last: once it is
    there it is whole, never without the rows that only its -wal holds. None goes back beside
    a database that another program made meanwhile."""
    live, aside = paths[0]
    if _is_there(live) and _is_there(aside):
        raise FileExistsError(live)
    for source, saved in reversed(paths):
        with suppress(FileNotFoundError):  # it never moved, or there was none
            saved.rename(source)


def is_restore_cut_off() -> bool:
    """Whether a restore is swapping the files now, or stopped while it did."""
    return _is_there(_restore_marker())


def finish_cut_off_restore() -> bool:
    """Leave the old database or the restored one, whole, after a swap that was cut off; True
    when the old one was put back. An `OSError` surfaces and the marker stays for the next try.
    Call it only when no restore can be running."""
    marker = _restore_marker()
    try:
        stamp = marker.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    is_put_back = False
    if not _is_there(_live_database()):  # there: the swap ended, or never began
        _put_back(_swap_paths(stamp))
        is_put_back = _is_there(_live_database())  # a new computer had none
    marker.unlink()
    return is_put_back


def _is_there(path: Path) -> bool:
    """`Path.exists` answers False on any error; here only a missing file does."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True
