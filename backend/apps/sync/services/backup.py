"""Create and verify sealed database copies, or restore one with the app stopped."""

from __future__ import annotations

import gzip
import logging
import sqlite3
import threading
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol
from uuid import UUID

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, backups, hooks
from apps.sync.errors import MachineBusy
from apps.sync.models import BackupProblem, Machine, ReceivedBundle
from apps.sync.services import transfer
from apps.sync.services.folder import SetupError, accepted_folder, check_folder
from apps.sync.services.lock import changing_folder, using_folder
from apps.sync.services.secrets import Keys, NotSetUp, read_key_sources, require_keys
from apps.sync.services.setup import NotThisMachineFolder
from apps.sync.services.transfer import (
    NoIdentityFile,
    SameMachineName,
    SyncError,
    SyncFolderFailed,
    check_restored_owner,
    claim_backup_owner,
)
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from shared.sqlite_errors import is_damage

logger = logging.getLogger("sync.backup")
_running = threading.Lock()
_BUSY_MESSAGE = "Đang sao lưu hoặc khôi phục; thử lại sau ít giây."
_MAX_CLOCK_AHEAD = timedelta(hours=1)
LOCKED_MESSAGE = (
    "Chương trình khác đang giữ file dữ liệu của app. Tắt nó (hoặc khởi động lại máy) rồi thử lại."
)
_NOT_REPLACED_MESSAGE = (
    "Không thay được cơ sở dữ liệu; kiểm tra file đang mở và các file before-restore."
)
_HAS_FOLDER_MESSAGE = "Máy này đã có thư mục đồng bộ. Đổi nó ở trang Đồng bộ."
_FOLDER_NOT_KEPT_MESSAGE = (
    "Không lưu được thư mục đã chọn trên máy này. Kiểm tra ổ đĩa còn chỗ trống rồi thử lại."
)
_NO_KEYS_MESSAGE = (
    "Chưa thấy chìa khóa để mở bản sao lưu. Đợi Google Drive tải xong, hoặc chép các file "
    "PV-Chia-khoa từ máy kia vào thư mục đồng bộ."
)
_NO_KEYS_NEW_PC_MESSAGE = f"{_NO_KEYS_MESSAGE} Đừng bấm “Bật đồng bộ”: máy sẽ thành một máy mới."
_KEYS_INCOMPLETE_MESSAGE = (
    "Chưa đọc được hết các file PV-Chia-khoa. Đợi Google Drive tải xong rồi thử lại."
)


class BackupError(Exception):
    """An error safe to show in the terminal or on a page. Its text names no command and no
    option: the command adds what only it offers."""

    def __init__(self, message: str, *, problem: BackupProblem | None = None) -> None:
        super().__init__(message)
        self.problem = problem


class AppRunning(BackupError):
    """The app, its restore page or a restore uses the data in another process."""

    def __init__(self) -> None:
        super().__init__("Personal Vault đang chạy; hãy tắt app trước khi khôi phục.")


class SyncFolderUnreadable(BackupError):
    def __init__(self) -> None:
        super().__init__(
            "Không đọc được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi thử lại."
        )


class NoBackupsFound(BackupError):
    def __init__(self) -> None:
        super().__init__(
            "Chưa thấy thư mục Google Drive có bản sao lưu. Mở Google Drive, đợi nó tải xong rồi "
            "thử lại."
        )


class BackupNotListed(BackupError):
    def __init__(self) -> None:
        super().__init__("Không thấy bản sao lưu này trong thư mục đồng bộ.")


class BadBackupName(BackupError):
    def __init__(self) -> None:
        super().__init__("Tên bản sao lưu không hợp lệ hoặc không thuộc máy này.")


class BackupNotOpened(BackupError):
    def __init__(self) -> None:
        super().__init__("Không mở được bản sao lưu: file hỏng hoặc thiếu chìa khóa.")


class BackupBusy(BackupError):
    """`MachineBusy` for a backup or a restore: the file may be good, so never `BackupNotOpened`."""

    def __init__(self) -> None:
        super().__init__(MachineBusy.public_message, problem=BackupProblem.UNEXPECTED)


class BackupFromNewerApp(BackupError):
    def __init__(self) -> None:
        super().__init__("Bản sao lưu dùng phiên bản app mới hơn; hãy cập nhật app trước.")


class MissingOwnBundles(BackupError):
    """This machine's own bundles are missing or unreadable; the owner may give them up."""

    def __init__(self, numbers: tuple[str, ...], *, is_waiting_missing: bool) -> None:
        self.numbers = numbers
        self.reason = (
            f"Thiếu hoặc không đọc được gói đồng bộ của máy này: {', '.join(numbers)}. "
            "Google Drive đang tải hoặc thiếu file PV-Chia-khoa thì đợi rồi "
            "thử lại trước khi bỏ hẳn."
        )
        self.waiting_note = (
            "Có một gói đang chờ gửi trong dữ liệu cũ không đọc được và chưa lên Google "
            "Drive: đợi cũng không có gói này."
            if is_waiting_missing
            else ""
        )
        super().__init__(f"{self.reason} {self.waiting_note}".rstrip())


@dataclass(frozen=True)
class BackupFile:
    name: str
    machine: str
    local_time: datetime
    size: int

    @property
    def stamp(self) -> str:
        """The part of its name that `open_backup` takes, and that an address holds."""
        return backups.stamp(self.local_time)


class LeftBehind(StrEnum):
    """Changes of the old database that the restored one will not have."""

    NONE = "none"
    SOME = "some"
    UNKNOWN = "unknown"  # the old database is not all readable, and none was found


@dataclass(frozen=True)
class RestoreChoice:
    """What the owner is told before "yes"."""

    backup: BackupFile
    given_up: range
    takes_over: bool  # this computer becomes the backup's machine: it was not that one
    sets_aside: bool  # a database is here, whole or not
    is_machine_known: bool  # False: no old database to compare the sync folder with
    is_waiting_lost: bool  # the old database alone holds an unsent bundle: it cannot be read
    left_behind: LeftBehind


def restore_notes(choice: RestoreChoice) -> list[str]:
    """What the owner must know before "yes", one sentence or two each."""
    notes = []
    if choice.takes_over:
        machine = choice.backup.machine
        notes.append(
            f"Máy này sẽ trở thành “{machine}”. Chỉ làm vậy khi máy “{machine}” cũ đã hỏng "
            "hoặc không dùng nữa: hai máy cùng tên sẽ làm hỏng đồng bộ."
        )
    if choice.sets_aside:
        notes.append(
            "Dữ liệu đang có trên máy này được cất sang file before-restore, không bị xóa."
        )
    match choice.left_behind:
        case LeftBehind.SOME:
            notes.append(
                "Trên máy này có thay đổi chưa đồng bộ và không có trong bản sao lưu này; sau "
                "khi khôi phục, chúng chỉ còn trong file before-restore. Muốn giữ thì mở app và "
                "đồng bộ trước."
            )
        case LeftBehind.UNKNOWN:
            notes.append(
                "Không đọc được hết dữ liệu cũ nên không biết có thay đổi nào chưa đồng bộ hay "
                "không; nếu có, chúng chỉ còn trong file before-restore."
            )
    if not choice.is_machine_known:
        notes.append(
            "Chỉ khôi phục khi Google Drive đã tải xong thư mục PV-Sync. Gói nào đến muộn "
            "hơn sẽ bị bỏ qua."
        )
    if choice.is_waiting_lost:
        notes.append(
            "Không đọc được một gói đang chờ gửi trong dữ liệu cũ; phần đó chỉ còn trong "
            "file before-restore."
        )
    if choice.given_up:
        first, last = choice.given_up[0], choice.given_up[-1]
        dropped = (
            f"Bỏ hẳn gói {first:06d} của máy này."
            if first == last
            else f"Bỏ hẳn các gói từ {first:06d} trở đi của máy này, kể cả gói vẫn đọc được."
        )
        notes.append(
            f"{dropped} Những gì máy kia chưa nhận từ các gói này sẽ mất; những gì nó đã nhận "
            "sẽ được gửi lại ở lần đồng bộ tới."
        )
    return notes


@dataclass(frozen=True)
class _CaughtUp:
    result: transfer.CatchUp
    # About a bundle that waits in the old database and cannot be read:
    is_waiting_lost: bool  # it is not in the copy either
    is_waiting_missing: bool  # a missing number is its own, and Drive has no such file


class _CatchUp(Protocol):
    def __call__(self, *, secret: str, now: datetime, through: int) -> transfer.CatchUp: ...


def _problem(kind: BackupProblem) -> BackupError:
    return BackupError(kind.label, problem=kind)


@contextmanager
def _one_backup_operation() -> Iterator[None]:
    with using_folder():  # first, as in a sync that makes a backup (lock.py: the order)
        if not _running.acquire(blocking=False):
            raise BackupError(_BUSY_MESSAGE)
        try:
            yield
        finally:
            _running.release()


def hold_data() -> None:
    """Keep every other program off the data, until this process ends or lets go of the lock."""
    try:
        is_taken = adapters.app_lock.take()
    except OSError:
        raise BackupError(LOCKED_MESSAGE) from None
    if not is_taken:
        raise AppRunning


@contextmanager
def only_program() -> Iterator[None]:
    """No other program uses the data meanwhile; this one may hold the lock already."""
    hold_data()
    try:
        yield
    finally:
        adapters.app_lock.release()


def finish_cut_off_restore() -> bool:
    """Before anything looks at the database: end a restore that was cut off while it swapped
    the files. True when the old database was put back."""
    try:
        if not adapters.is_restore_cut_off():
            return False
        # The marker may be that of a restore at work, in another process or in this one.
        with only_program(), _one_backup_operation():
            return adapters.finish_cut_off_restore()
    except OSError:
        raise BackupError(LOCKED_MESSAGE) from None


def _clear_staging(*, now: datetime) -> None:
    try:
        adapters.clear_backup_staging(now=now)
    except OSError:
        raise BackupError(
            "Không dọn được thư mục tạm của bản sao lưu.", problem=BackupProblem.UNEXPECTED
        ) from None


def _local(now: datetime) -> datetime:
    return timezone.localtime(now, timezone.get_default_timezone())


def _folder(machine: str) -> adapters.BackupFolder:
    try:
        folder = adapters.backup_folder(machine)
    except OSError:
        folder = None  # chosen but gone or unreadable: the same folder problem
    if folder is None:
        raise _problem(BackupProblem.FOLDER)
    return folder


def _file(folder: adapters.BackupFolder, name: str) -> BackupFile:
    parsed = backups.parse_backup_name(name)
    if parsed is None or parsed[0] != folder.machine:
        raise BadBackupName
    return BackupFile(name, *parsed, folder.size(name))


def _backups_in(folder: adapters.SyncFolder, *, machine: str | None = None) -> list[BackupFile]:
    """The backups of `machine`, or of every machine, in `folder`, newest first; an `OSError`
    surfaces."""
    found = [
        BackupFile(name, *parsed, folder.size(name))
        for name in folder.names()
        if (parsed := backups.parse_backup_name(name)) is not None and machine in (None, parsed[0])
    ]
    return sorted(found, key=lambda backup: (backup.local_time, backup.name), reverse=True)


def list_backups(*, folder: str | None = None) -> list[BackupFile]:
    """The backups this computer can restore, newest first, without opening their content or
    the live database: its own, or those of every machine when no old database says which
    machine it was. `folder` names where to look then."""
    finish_cut_off_restore()
    live = _known_machine()
    if live is None:
        return _find_backups(folder)[1]
    machine = live.owner[0]
    if not _uses_kept_folder(folder):
        return _find_backups(folder, machine=machine)[1]
    try:
        return _backups_in(_folder(machine), machine=machine)
    except OSError:
        raise _problem(BackupProblem.FOLDER) from None


def _known_machine() -> adapters.OfflineMachine | None:
    """The machine of the live database, or None when it has none to tell (a new computer, a
    damaged file). One that another program holds stops everything."""
    live = adapters.offline_machine()
    if live is adapters.NoMachine.LOCKED:
        raise BackupError(LOCKED_MESSAGE)
    return live if isinstance(live, adapters.OfflineMachine) else None


def _uses_kept_folder(named: str | None) -> bool:
    """Whether a known machine restores from the folder it keeps. The owner may name another
    one only while that cannot be used: the page that changes it may not open, since the
    database may be damaged everywhere but in the machine's row."""
    if _can_use_kept_folder():
        if named is not None:
            raise BackupError(_HAS_FOLDER_MESSAGE)
        return True
    if named is None:
        raise SyncFolderUnreadable
    return False


def _can_use_kept_folder() -> bool:
    try:
        base = adapters.sync_base_dir()
        if base is None:
            return False
        next(base.iterdir(), None)
        for part in (adapters.BACKUP_FOLDER_NAME, adapters.FOLDER_NAME):
            adapters.SyncFolder(base / part).names()
    except OSError:
        return False
    return True


def _folders_to_search() -> Iterator[Path]:
    """The kept folder, then the ones found. A kept one that is gone or cannot be read is an
    `OSError`: Google Drive may only not be running, so no other is taken in its place."""
    kept = adapters.sync_base_dir()
    if kept is not None:
        yield kept
    if settings.SYNC_DIR is not None:
        return
    for found in adapters.drive_finder.candidates():
        try:
            check_folder(found)
        except SetupError:
            continue
        yield found


def _find_backups(
    named: str | None, *, machine: str | None = None
) -> tuple[Path, list[BackupFile]]:
    """Where to restore from without the folder in use, and what is there (of `machine`, when
    known): the folder the owner named, else the first one that holds a backup. Keeps nothing."""
    try:
        for base in _folders_to_search() if named is None else [accepted_folder(named)]:
            found = _backups_in(
                adapters.SyncFolder(base / adapters.BACKUP_FOLDER_NAME), machine=machine
            )
            if found:
                return base, found
    except SetupError as error:
        raise BackupError(error.public_message) from None
    except OSError:
        raise SyncFolderUnreadable from None
    raise NoBackupsFound


@sensitive_variables()
def _check_own_folder(base: Path, *, live: adapters.OfflineMachine) -> None:
    """Refuse a folder that does not know this machine, as changing the folder on the page
    does: its waiting bundle would be delivered there."""
    machine, machine_id = live.owner
    secret = _restore_keys(live, base=base).ring
    folder = adapters.SyncFolder(base / adapters.FOLDER_NAME)
    try:
        if not transfer.holds_machine(folder, machine, machine_id, secret=secret):
            raise NoIdentityFile(machine)
    except SameMachineName:
        raise BackupError(NotThisMachineFolder.public_message) from None
    except SyncError as error:
        raise BackupError(error.public_message) from None
    except OSError:
        raise SyncFolderUnreadable from None


def _keep_folder_of(name: str, *, live: adapters.OfflineMachine | None, named: str | None) -> str:
    """Keep the folder that holds backup `name` as this computer's own; the machine that made
    it. Call it before the restore uses the folder (lock.py)."""
    base, found = _find_backups(named, machine=None if live is None else live.owner[0])
    machine = next((backup.machine for backup in found if backup.name == name), None)
    if machine is None:
        raise BackupNotListed
    if live is not None:
        _check_own_folder(base, live=live)
    try:
        with changing_folder():
            adapters.keep_base_dir(base)
    except SyncError as error:
        raise BackupError(error.public_message) from None
    except OSError:
        raise BackupError(_FOLDER_NOT_KEPT_MESSAGE) from None
    return machine


@sensitive_variables()
def _backup_keys() -> Keys:
    try:
        return require_keys()
    except NotSetUp:
        raise _problem(BackupProblem.NOT_SET_UP) from None
    except SyncFolderFailed:
        raise _problem(BackupProblem.FOLDER) from None


@sensitive_variables()
def _open_sealed(sealed: bytes, *, secret: str) -> bytes:
    try:
        return gzip.decompress(adapters.unseal(sealed, secret))
    except MachineBusy:
        raise BackupBusy from None
    except adapters.CannotOpen, gzip.BadGzipFile, EOFError, zlib.error:
        raise BackupNotOpened from None


@sensitive_variables()
def _opened(folder: adapters.BackupFolder, name: str, *, secret: str) -> bytes:
    return _open_sealed(folder.read(name), secret=secret)


def _next_backup_slot(
    folder: adapters.BackupFolder, machine: Machine, start: datetime
) -> tuple[datetime, str]:
    """Pick the backup time and filename after the lock is held. Use `last_backup_at`
    only when it is at most one hour ahead of `start` (so rapid backups never recycle a
    pruned second, while a far-future wrong clock reading does not poison later copies)."""
    try:
        existing = set(folder.names())
    except OSError:
        raise _problem(BackupProblem.FOLDER) from None
    last = Machine.objects.values_list("last_backup_at", flat=True).get(pk=machine.pk)
    at = last if last is not None and start < last <= start + _MAX_CLOCK_AHEAD else start
    name = backups.backup_name(machine.name, _local(at))
    while name in existing:
        at += timedelta(seconds=1)
        name = backups.backup_name(machine.name, _local(at))
    return at, name


@sensitive_variables()
def _seal_copy(
    machine: Machine, folder: adapters.BackupFolder, name: str, *, keys: Keys, now: datetime
) -> None:
    sealing = keys.sealing
    if sealing is None:
        raise _problem(BackupProblem.FOLDER)
    with TemporaryDirectory(prefix=adapters.BACKUP_TEMP_PREFIX, dir=settings.DATA_DIR) as directory:
        path = Path(directory) / "copy.sqlite3"
        adapters.database_copy.copy_to(path)
        if not adapters.database_copy.is_intact(path):
            raise _problem(BackupProblem.DAMAGED_COPY)
        if adapters.backup_owner(path) != (machine.name, machine.machine_id):
            raise _problem(BackupProblem.CHECK_FAILED)
        try:
            claim_backup_owner(machine, keys=keys, now=now)
        except MachineBusy:
            raise BackupBusy from None  # the folder is fine
        except SyncError as error:
            raise BackupError(error.public_message, problem=BackupProblem.FOLDER) from None
        data = path.read_bytes()
        sealed = adapters.seal(gzip.compress(data, compresslevel=6), sealing)
        # Checked before it is written: a busy machine then leaves no unchecked file behind.
        try:
            holds_copy = _open_sealed(sealed, secret=keys.ring) == data
        except BackupNotOpened:
            holds_copy = False
        if not holds_copy:
            raise _problem(BackupProblem.CHECK_FAILED)
        try:
            folder.write_new(name, sealed)
        except FileExistsError:
            raise BackupError("Bản sao lưu cùng giây đã tồn tại; thử lại sau ít giây.") from None
        except OSError:
            raise _problem(BackupProblem.FOLDER) from None
        try:
            is_written = folder.read(name) == sealed
        except OSError:
            is_written = False
        if not is_written:
            try:
                folder.delete(name)
            except OSError:
                raise BackupError(
                    f"{BackupProblem.CHECK_FAILED.label} Không xóa được file này.",
                    problem=BackupProblem.CHECK_FAILED,
                ) from None
            raise _problem(BackupProblem.CHECK_FAILED)


def _keep_problem(machine: Machine, problem: BackupProblem, *, now: datetime) -> None:
    Machine.objects.filter(pk=machine.pk).update(backup_problem=problem, backup_problem_at=now)


@sensitive_variables()
def _backup(machine: Machine, *, now: datetime) -> str:
    try:
        _clear_staging(now=now)
        folder = _folder(machine.name)  # first: a gone folder also hides the key files
        loaded = _backup_keys()
        if loaded.sealing is None:
            raise _problem(BackupProblem.FOLDER)
        hooks.run_before_backup(now=now)  # before the copy, which then holds what they saved
        backup_at, name = _next_backup_slot(folder, machine, now)
        _seal_copy(machine, folder, name, keys=loaded, now=now)
        Machine.objects.filter(pk=machine.pk).update(
            last_backup_at=backup_at,
            last_backup_name=name,
            backup_problem="",
            backup_problem_at=None,
        )
        try:
            for old in backups.to_delete(folder.names(), machine=machine.name):
                if old != name:  # the clock may have moved back before this backup
                    folder.delete(old)
        except OSError:
            raise _problem(BackupProblem.FOLDER) from None
    except BackupError as error:
        if error.problem is not None:
            _keep_problem(machine, error.problem, now=now)
        raise
    except Exception as error:
        # The original message may hold local paths or private data.
        logger.error("backup failed (%s)", type(error).__name__)
        _keep_problem(machine, BackupProblem.UNEXPECTED, now=now)
        raise _problem(BackupProblem.UNEXPECTED) from None
    return name


def backup_for_push(machine: Machine, *, now: datetime) -> str:
    """Make an ordinary backup for a push, waiting if another backup is running."""
    # Lock order (lock.py): one sync -> using the folder -> one backup (here). The backup being
    # waited for already uses the folder and never starts a sync, so this cannot deadlock.
    with _running:
        return _backup(machine, now=now)


def backup_now(*, now: datetime) -> str:
    with _one_backup_operation():
        machine = Machine.objects.first()
        if machine is None:
            raise _problem(BackupProblem.NOT_SET_UP)
        return _backup(machine, now=now)


def backup_if_due(*, now: datetime) -> str | None:
    with _one_backup_operation():
        machine = Machine.objects.first()
        if machine is None:
            return None
        last = machine.last_backup_at
        if last is not None and _local(last).date() == _local(now).date():
            return None
        return _backup(machine, now=now)


@sensitive_variables()
def _restore_keys(live: adapters.OfflineMachine | None, *, base: Path | None = None) -> Keys:
    """The keys known here and in `base` (by default the folder in use); writes none.

    Without the old database, or without keys of its own, every key file must be read: a bundle
    that no key opens counts as damaged, and it may be the one that shows the copy is outdated."""
    sources = read_key_sources(base)
    loaded = sources.to_keys()
    has_part_of_them = loaded is not None and not sources.ring_keys
    if not sources.is_complete and (live is None or has_part_of_them):
        raise BackupError(_KEYS_INCOMPLETE_MESSAGE)
    if loaded is not None:
        return loaded
    if not sources.is_complete:
        raise _problem(BackupProblem.FOLDER)
    raise BackupError(_NO_KEYS_NEW_PC_MESSAGE if live is None else _NO_KEYS_MESSAGE)


@sensitive_variables()
def _check_schema(
    path: Path, *, machine: str, live: adapters.OfflineMachine | None, secret: str
) -> tuple[bool, bool]:
    """Whether the copy needs migrating, and whether it is the machine of the old database."""
    if not adapters.database_copy.is_intact(path):
        raise _problem(BackupProblem.DAMAGED_COPY)
    try:
        applied, machine_id = adapters.prepare_restore(path, machine=machine)
        is_same_machine = live is not None and machine_id == live.owner[1]
        if not check_restored_owner(machine, machine_id, secret=secret) and not is_same_machine:
            if live is None:
                raise NoIdentityFile(machine)
            raise BackupError("Chưa thấy file định danh của máy này trong thư mục đồng bộ.")
    except adapters.ForeignBackup, SameMachineName:
        owner = f"máy “{machine}”" if live is None else "máy này"
        raise BackupError(f"Cơ sở dữ liệu trong bản sao lưu không thuộc {owner}.") from None
    except SyncError as error:
        raise BackupError(error.public_message) from None
    except sqlite3.DatabaseError, ValueError:
        raise _problem(BackupProblem.DAMAGED_COPY) from None
    if adapters.is_from_newer_app(applied):
        raise BackupFromNewerApp
    return not adapters.migrations_here() <= applied, is_same_machine


@sensitive_variables()
def _catch_up_candidate(
    path: Path,
    *,
    secret: str,
    now: datetime,
    old: adapters.OfflineMachine | None,
    migrate: bool,
    catch_up: _CatchUp,
) -> _CaughtUp:
    """Bring the copy up to date; `old` is the old database when it is the same machine's."""
    try:
        with adapters.restore_connection(path):
            if migrate:
                call_command("migrate", interactive=False, verbosity=0)
            if old is None:
                return _CaughtUp(catch_up(secret=secret, now=now, through=0), False, False)
            machine, number = old.owner[0], old.waiting_number
            is_damaged = old.is_outgoing_damaged
            if old.outgoing is not None:
                is_damaged = not transfer.deliver_offline_outgoing(
                    machine, sequence=number, data=old.outgoing[1], secret=secret
                )
            # Asked first: catching up changes the copy's numbers. A copy at or past a number
            # holds what that bundle carried.
            is_in_copy = 0 < number <= Machine.objects.get().sequence
            result = catch_up(secret=secret, now=now, through=old.sequence)
            came_back = ReceivedBundle.objects.filter(
                machine=machine, sequence=number, given_up_at__isnull=True
            )
            return _CaughtUp(
                result,
                is_waiting_lost=is_damaged and not is_in_copy and not came_back.exists(),
                # Never on a guessed number: that bundle may have been delivered long ago.
                is_waiting_missing=is_damaged
                and old.is_waiting_number_read
                and any(first <= number <= last for first, last in result.lost_runs)
                and not transfer.has_own_file(machine, number),
            )
    except SyncError as error:
        raise BackupError(error.public_message) from None
    except DatabaseError, CommandError, InconsistentMigrationHistory:
        raise BackupError("Không cập nhật được dữ liệu trong bản sao lưu đã chọn.") from None


def _add_from_old_database(candidate: Path, *, now: datetime) -> None:
    """Let the modules bring into the copy what neither it nor the bundles have. The old
    database may be the very reason for the restore, so nothing here stops it but a busy machine:
    that says nothing against what the old database has, and the restore can be tried again."""
    try:
        with adapters.offline_database() as old:
            if old is not None:
                with adapters.restore_connection(candidate):
                    hooks.run_before_install(old=old, now=now)
    except MachineBusy:
        raise BackupBusy from None
    except (OSError, sqlite3.Error) as error:
        logger.warning("the old database could not be opened (%s)", type(error).__name__)


def _lacks_any(candidate: Path, revs: set[UUID]) -> bool:
    with adapters.restore_connection(candidate):
        changes = vault_selectors.list_changes(mode=PrivacyMode.PRIVATE)  # revs only, none shown
        return any(
            len(set(changes.filter(rev__in=chunk).values_list("rev", flat=True))) < len(chunk)
            for chunk in batched(revs, 500, strict=False)
        )


def _left_behind(candidate: Path, *, is_same_machine: bool) -> LeftBehind:
    """Whether changes stay only in the old database: never sent, and not in the copy either. In
    a doubt it warns, since a warning too few costs data; nothing here stops the restore."""
    try:
        with adapters.offline_database() as old:
            if old is None:
                return LeftBehind.NONE
            revs, is_complete = vault.old_unsent_revs(old)
            if _lacks_any(candidate, revs):
                return LeftBehind.SOME
            # A waiting bundle is delivered only from a database of the backup's own machine.
            if not is_same_machine and adapters.may_hold_waiting_bundle(old):
                return LeftBehind.SOME
    except (OSError, sqlite3.Error, DatabaseError) as error:  # the last one: from the copy
        # A file that is no whole database is often the reason for this restore, and the note
        # says so itself; anything else is worth a warning.
        is_no_database = isinstance(error, sqlite3.Error) and is_damage(error)
        level = logging.DEBUG if is_no_database else logging.WARNING
        logger.log(level, "the old changes could not be read (%s)", type(error).__name__)
        return LeftBehind.UNKNOWN
    return LeftBehind.NONE if is_complete else LeftBehind.UNKNOWN


def _refuse_incomplete(caught_up: _CaughtUp) -> None:
    result = caught_up.result
    if result.lost:
        raise MissingOwnBundles(result.lost, is_waiting_missing=caught_up.is_waiting_missing)
    if result.waiting:  # for a bundle of the other machine: giving up ours would not help
        numbers = ", ".join(result.waiting)
        raise BackupError(
            f"Thiếu hoặc chưa xử lý được gói đồng bộ của máy này: {numbers}. "
            "Đợi hoặc khôi phục file của máy kia trên Google Drive, hoặc chọn bản sao lưu "
            "mới hơn."
        )


def restore_backup(
    name: str,
    *,
    now: datetime,
    confirm: Callable[[RestoreChoice], bool] | None = None,
    folder: str | None = None,
) -> bool:
    return _restore(
        name, now=now, confirm=confirm, folder=folder, catch_up=transfer.restore_catchup
    )


def restore_backup_giving_up(
    name: str,
    *,
    now: datetime,
    confirm: Callable[[RestoreChoice], bool] | None = None,
    folder: str | None = None,
) -> bool:
    return _restore(
        name, now=now, confirm=confirm, folder=folder, catch_up=transfer.restore_catchup_giving_up
    )


@only_program()  # from before the first look at the database until the new one is in place
@sensitive_variables()
def _restore(
    name: str,
    *,
    now: datetime,
    confirm: Callable[[RestoreChoice], bool] | None,
    folder: str | None,
    catch_up: _CatchUp,
) -> bool:
    # Pattern: Strategy — choose how the offline copy handles a lost own bundle.
    # Before anything can refuse: what a crash left is a plain copy, and may fill the disk.
    _clear_staging(now=now)
    finish_cut_off_restore()
    live = _known_machine()
    if live is not None and _uses_kept_folder(folder):
        machine = live.owner[0]
    else:
        machine = _keep_folder_of(name, live=live, named=folder)
    with _one_backup_operation():
        source = _folder(machine)  # first: a gone folder also hides the key files
        secret = _restore_keys(live).ring
        try:
            found = _file(source, name)
            data = _opened(source, name, secret=secret)
        except OSError:
            raise BackupError("Không đọc được file sao lưu đã chọn.") from None
        try:
            with TemporaryDirectory(
                prefix=adapters.RESTORE_TEMP_PREFIX,
                dir=settings.DATA_DIR,
                # An antivirus may hold it after the restore worked; a later sweep removes it.
                ignore_cleanup_errors=True,
            ) as directory:
                candidate = Path(directory) / "copy.sqlite3"
                candidate.write_bytes(data)
                migrate, is_same_machine = _check_schema(
                    candidate, machine=machine, live=live, secret=secret
                )
                caught_up = _catch_up_candidate(
                    candidate,
                    secret=secret,
                    now=now,
                    old=live if is_same_machine else None,
                    migrate=migrate,
                    catch_up=catch_up,
                )
                _refuse_incomplete(caught_up)
                choice = RestoreChoice(
                    backup=found,
                    given_up=caught_up.result.given_up,
                    takes_over=not is_same_machine,
                    sets_aside=adapters.has_live_database(),
                    is_machine_known=live is not None,
                    is_waiting_lost=caught_up.is_waiting_lost,
                    left_behind=_left_behind(candidate, is_same_machine=is_same_machine),
                )
                if confirm is not None and not confirm(choice):
                    return False
                _add_from_old_database(candidate, now=now)
                adapters.install_restore(candidate, stamp=_local(now).strftime("%Y%m%d-%H%M%S"))
        except OSError, DatabaseError:
            raise BackupError(_NOT_REPLACED_MESSAGE) from None
    return True
