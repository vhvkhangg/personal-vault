"""Open one of this machine's backups to look into it (docs/modules/sync.md → Looking into a backup
(S9a)). It holds every NSFW record too, so both functions refuse any mode but PRIVATE first. Reads
only: neither the database in use, nor a file, nor the key store changes."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.backup_copy import CopyProblem
from apps.sync.models import Machine
from apps.sync.services.backup import (
    BackupError,
    BackupFile,
    BackupFromNewerApp,
    BackupNotOpened,
    BadBackupName,
    SyncFolderUnreadable,
    _backups_in,
    _file,
    _folder,
    _opened,
)
from apps.sync.services.lock import using_folder
from apps.sync.services.secrets import KeyStoreUnreadable, NotSetUp, read_key_sources
from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.open_backup")

type Records = dict[tuple[str, UUID], dict[str, Any]]
type _Key = tuple[Path | None, UUID, str]  # the sync folder, the machine, the file


class NeedsPin(BackupError):
    def __init__(self) -> None:
        super().__init__("Nhập PIN để xem bản cũ.")


class SyncNotOn(BackupError):
    def __init__(self) -> None:
        super().__init__(NotSetUp.public_message)


class BackupCleared(BackupError):
    def __init__(self) -> None:
        super().__init__("Bản sao lưu này không còn: app chỉ giữ một số bản cũ. Chọn một bản khác.")


class BackupDamaged(BackupError):
    def __init__(self) -> None:
        super().__init__("Bản sao lưu này bị hỏng. Chọn một bản khác.")


class NotOwnBackup(BackupError):
    def __init__(self) -> None:
        super().__init__("Bản sao lưu này không phải của máy này.")


class AlreadyOpening(BackupError):
    def __init__(self) -> None:
        super().__init__("Đang mở một bản sao lưu; thử lại sau ít giây.")


class BackupUnread(BackupError):
    def __init__(self) -> None:
        super().__init__("Chưa đọc được bản sao lưu này. Thử lại, hoặc chọn một bản khác.")


@dataclass(frozen=True)
class OpenBackup:
    name: str
    local_time: datetime
    records: Records = field(repr=False)  # each in the form of `shared.plain_json`


# Of two requests at once, the one that waited may have read its clock a moment earlier.
_SAME_MOMENT = timedelta(seconds=1)


class LastOpened:
    """The records of the last opened backup, in memory only and until `kept_for` after their last
    use, so that a list, a search and five records do not each open it again. One opening at a
    time."""

    def __init__(
        self,
        *,
        kept_for: timedelta = timedelta(minutes=10),
        waits_for: timedelta = timedelta(seconds=30),
    ) -> None:
        self._kept_for = kept_for
        self._waits_for = waits_for
        self._opening = threading.Lock()
        self._guard = threading.Lock()  # of what follows
        self._held: tuple[_Key, OpenBackup] | None = None
        self._used_at: datetime | None = None
        self._timer: threading.Timer | None = None

    @contextmanager
    def one_opening(self) -> Iterator[None]:
        if not self._opening.acquire(timeout=self._waits_for.total_seconds()):
            raise AlreadyOpening
        try:
            yield
        finally:
            self._opening.release()

    def get(self, key: _Key, *, now: datetime) -> OpenBackup | None:
        with self._guard:
            if self._held is None or self._used_at is None or self._held[0] != key:
                return None
            if not -_SAME_MOMENT <= now - self._used_at < self._kept_for:
                self._empty()  # too old, or the clock was set back and nobody can tell
                return None
            self._use(max(now, self._used_at))
            return self._held[1]

    def keep(self, key: _Key, backup: OpenBackup, *, now: datetime) -> None:
        with self._guard:
            self._held = key, backup
            self._use(now)

    def _use(self, now: datetime) -> None:
        """Start the time over; without a timer to drop them, the records are dropped now."""
        try:
            timer = threading.Timer(self._kept_for.total_seconds(), self._time_is_up)
            timer.daemon = True
            timer.start()
        except Exception:  # Windows gave no thread, or no memory for one
            self._empty()
            raise
        if self._timer is not None:
            self._timer.cancel()
        self._timer = timer
        self._used_at = now

    def _time_is_up(self) -> None:
        with self._guard:
            # A timer cancelled too late, while it waited here, must not drop what was just used.
            if threading.current_thread() is self._timer:
                self._empty()

    def _empty(self) -> None:
        self._held = self._used_at = None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None


last_opened = LastOpened()


def own_backups(*, mode: PrivacyMode) -> list[BackupFile]:
    """This machine's backups, newest first, by their names only. The page shows the minute: of two
    made in one, only the newer."""
    _require_pin(mode)
    machine = _machine()
    folder = _folder_of(machine)
    try:
        found = _backups_in(folder, machine=machine.name)
    except OSError:
        raise SyncFolderUnreadable from None
    by_minute: dict[datetime, BackupFile] = {}
    for backup in found:
        by_minute.setdefault(backup.local_time.replace(second=0), backup)
    return list(by_minute.values())


@sensitive_variables()
def open_backup(at: str, *, mode: PrivacyMode, now: datetime) -> OpenBackup:
    """This machine's backup made `at` (the stamp in its file name, `20261220-081532`). It takes
    seconds, unless it is the one opened last."""
    _require_pin(mode)
    # To the end: what is kept in memory is known by this folder and this machine.
    with using_folder():
        machine = _machine()
        name = f"{machine.name}-{at}.bak.age"
        key = _base_dir(), machine.machine_id, name
        with fixed_texts():
            found = last_opened.get(key, now=now)
            if found is not None:
                return found
            with last_opened.one_opening():
                found = last_opened.get(key, now=now)  # whoever was waited for may have opened it
                if found is None:
                    found = _open(machine, name)
                    last_opened.keep(key, found, now=now)
                return found


def _require_pin(mode: PrivacyMode) -> None:
    if mode is not PrivacyMode.PRIVATE:
        raise NeedsPin


def _machine() -> Machine:
    machine = Machine.objects.first()
    if machine is None:
        raise SyncNotOn
    return machine


def _base_dir() -> Path | None:
    try:
        return adapters.chosen_base_dir()
    except OSError:
        raise SyncFolderUnreadable from None


def _folder_of(machine: Machine) -> adapters.BackupFolder:
    try:
        return _folder(machine.name)
    except BackupError:  # a backup's own text speaks of writing too
        raise SyncFolderUnreadable from None


@sensitive_variables()
def _secret() -> str:
    """Every key known here. Not `load_keys`, which also puts missing keys back: a sync's work."""
    sources = read_key_sources()
    loaded = sources.to_keys()
    if loaded is not None:
        return loaded.ring
    if not sources.is_complete:
        raise SyncFolderUnreadable
    if sources.stored is None:
        raise BackupError(KeyStoreUnreadable.public_message)
    raise BackupNotOpened  # sync is on, but this machine's keys are gone


@contextmanager
def fixed_texts() -> Iterator[None]:
    """Whatever fails without a text of its own, while a backup is opened or compared, gets the last
    one, and leaves only its type in the log: its own text may hold a path or what the backup holds,
    and so may the frames it came through."""
    try:
        yield
    except BackupError:
        raise
    except Exception as error:
        logger.error("opening or comparing a backup failed (%s)", type(error).__name__)
        raise BackupUnread from None


@sensitive_variables()
def _open(machine: Machine, name: str) -> OpenBackup:
    file, data = _unsealed(machine, name)
    records = _records(adapters.backup_reader.read(data), machine=machine)
    return OpenBackup(name=file.name, local_time=file.local_time, records=records)


@sensitive_variables()
def _unsealed(machine: Machine, name: str) -> tuple[BackupFile, bytes]:
    folder = _folder_of(machine)  # first: a gone folder also hides the key files
    secret = _secret()
    try:
        return _file(folder, name), _opened(folder, name, secret=secret)
    except BadBackupName, FileNotFoundError:
        raise BackupCleared from None
    except OSError:
        raise SyncFolderUnreadable from None


class _WrongAnswer(Exception):
    pass


@sensitive_variables()
def _records(answer: bytes, *, machine: Machine) -> Records:
    """The records of a child's answer (`backup_copy.read_copy`), once it is this machine's."""
    match json.loads(answer):
        case {"problem": CopyProblem.DAMAGED}:
            raise BackupDamaged
        case {"problem": CopyProblem.NEWER}:
            raise BackupFromNewerApp
        case {"machine": [str(name), str(machine_id)], "records": list(rows)}:
            if (name, machine_id) != (machine.name, str(machine.machine_id)):
                raise NotOwnBackup
            return dict(_record(row) for row in rows)
    raise _WrongAnswer


@sensitive_variables()
def _record(row: object) -> tuple[tuple[str, UUID], dict[str, Any]]:
    match row:
        case [str(entity), str(entity_id), dict(record)]:
            return (entity, UUID(entity_id)), record
    raise _WrongAnswer
