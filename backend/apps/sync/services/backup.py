"""Create and verify sealed database copies, or restore one with the app stopped."""

from __future__ import annotations

import gzip
import hashlib
import logging
import sqlite3
import threading
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.db.migrations.loader import MigrationLoader
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, backups, hooks
from apps.sync.models import BackupProblem, Machine
from apps.sync.services import transfer
from apps.sync.services.lock import using_folder
from apps.sync.services.secrets import Keys, NotSetUp, require_keys
from apps.sync.services.transfer import (
    SameMachineName,
    SyncError,
    SyncFolderFailed,
    check_restored_owner,
    claim_backup_owner,
)

logger = logging.getLogger("sync.backup")
_running = threading.Lock()
_BUSY_MESSAGE = "Đang sao lưu hoặc khôi phục; thử lại sau ít giây."
_MAX_CLOCK_AHEAD = timedelta(hours=1)


class BackupError(Exception):
    """An error safe to show in the terminal or on the PRIVATE status page."""

    def __init__(self, message: str, *, problem: BackupProblem | None = None) -> None:
        super().__init__(message)
        self.problem = problem


@dataclass(frozen=True)
class BackupFile:
    name: str
    local_time: datetime
    size: int


@dataclass(frozen=True)
class RestoreChoice:
    backup: BackupFile
    given_up: range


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
        raise BackupError("Tên bản sao lưu không hợp lệ hoặc không thuộc máy này.")
    return BackupFile(name, parsed[1], folder.size(name))


def list_backups() -> list[BackupFile]:
    """List this machine's backups, newest first, without opening their content."""
    machine = Machine.objects.first()
    if machine is None:
        raise _problem(BackupProblem.NOT_SET_UP)
    folder = _folder(machine.name)
    try:
        return [
            _file(folder, name)
            for name in reversed(folder.names())
            if (parsed := backups.parse_backup_name(name)) is not None and parsed[0] == machine.name
        ]
    except OSError:
        raise _problem(BackupProblem.FOLDER) from None


@sensitive_variables()
def _backup_keys(*, repair: bool = True) -> Keys:
    try:
        return require_keys(repair=repair)
    except NotSetUp:
        raise _problem(BackupProblem.NOT_SET_UP) from None
    except SyncFolderFailed:
        raise _problem(BackupProblem.FOLDER) from None


@sensitive_variables()
def _opened(folder: adapters.BackupFolder, name: str, *, secret: str) -> bytes:
    try:
        return gzip.decompress(adapters.unseal(folder.read(name), secret))
    except adapters.CannotOpen, gzip.BadGzipFile, EOFError, zlib.error:
        raise BackupError("Không mở được bản sao lưu: file hỏng hoặc thiếu chìa khóa.") from None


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
        except SyncError as error:
            raise BackupError(error.public_message, problem=BackupProblem.FOLDER) from None
        data = path.read_bytes()
        sealed = adapters.seal(gzip.compress(data, compresslevel=6), sealing)
        try:
            folder.write_new(name, sealed)
        except FileExistsError:
            raise BackupError("Bản sao lưu cùng giây đã tồn tại; thử lại sau ít giây.") from None
        except OSError:
            raise _problem(BackupProblem.FOLDER) from None
        try:
            matches = (
                hashlib.sha256(data).digest()
                == hashlib.sha256(_opened(folder, name, secret=keys.ring)).digest()
            )
        except BackupError, OSError:
            matches = False
        if not matches:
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


def _require_stopped_app() -> None:
    if adapters.app_is_running():
        raise BackupError("Personal Vault đang chạy; hãy tắt app trước khi khôi phục.")


@sensitive_variables()
def _check_schema(path: Path, *, live: adapters.OfflineMachine, secret: str) -> tuple[bool, bool]:
    if not adapters.database_copy.is_intact(path):
        raise _problem(BackupProblem.DAMAGED_COPY)
    try:
        machine, local_id = live.owner
        applied, machine_id = adapters.prepare_restore(path, machine=machine)
        if not check_restored_owner(machine, machine_id, secret=secret) and machine_id != local_id:
            raise BackupError("Chưa thấy file định danh của máy này trong thư mục đồng bộ.")
    except adapters.ForeignBackup, SameMachineName:
        raise BackupError("Cơ sở dữ liệu trong bản sao lưu không thuộc máy này.") from None
    except SyncError as error:
        raise BackupError(error.public_message) from None
    except sqlite3.DatabaseError, ValueError:
        raise _problem(BackupProblem.DAMAGED_COPY) from None
    known = MigrationLoader(None).disk_migrations
    project_apps = {app.label for app in apps.get_app_configs() if app.name.startswith("apps.")}
    if any(key[0] in project_apps and key not in known for key in applied):
        raise BackupError("Bản sao lưu dùng phiên bản app mới hơn; hãy cập nhật app trước.")
    return not known.keys() <= applied, machine_id == local_id


@sensitive_variables()
def _catch_up_candidate(
    path: Path, *, secret: str, now: datetime, through: int, migrate: bool, catch_up: _CatchUp
) -> transfer.CatchUp:
    try:
        with adapters.restore_connection(path):
            if migrate:
                call_command("migrate", interactive=False, verbosity=0)
            return catch_up(secret=secret, now=now, through=through)
    except SyncError as error:
        raise BackupError(error.public_message) from None
    except DatabaseError, CommandError, InconsistentMigrationHistory:
        raise BackupError("Không cập nhật được dữ liệu trong bản sao lưu đã chọn.") from None


def restore_backup(
    name: str,
    *,
    now: datetime,
    confirm: Callable[[RestoreChoice], bool] | None = None,
) -> bool:
    return _restore(name, now=now, confirm=confirm, catch_up=transfer.restore_catchup)


def restore_backup_giving_up(
    name: str,
    *,
    now: datetime,
    confirm: Callable[[RestoreChoice], bool] | None = None,
) -> bool:
    return _restore(name, now=now, confirm=confirm, catch_up=transfer.restore_catchup_giving_up)


@sensitive_variables()
def _restore(
    name: str,
    *,
    now: datetime,
    confirm: Callable[[RestoreChoice], bool] | None,
    catch_up: _CatchUp,
) -> bool:
    # Pattern: Strategy — choose how the offline copy handles a lost own bundle.
    with _one_backup_operation():
        _require_stopped_app()
        _clear_staging(now=now)
        live = adapters.offline_machine()
        if live is None:
            raise _problem(BackupProblem.NOT_SET_UP)
        folder = _folder(live.owner[0])  # first: a gone folder also hides the key files
        secret = _backup_keys(repair=False).ring
        try:
            found = _file(folder, name)
            data = _opened(folder, name, secret=secret)
        except OSError:
            raise BackupError("Không đọc được file sao lưu đã chọn.") from None
        try:
            with TemporaryDirectory(
                prefix=adapters.RESTORE_TEMP_PREFIX, dir=settings.DATA_DIR
            ) as directory:
                candidate = Path(directory) / "copy.sqlite3"
                candidate.write_bytes(data)
                migrate, same_machine = _check_schema(candidate, live=live, secret=secret)
                through = live.sequence if same_machine else 0
                if same_machine and live.outgoing is not None:
                    copy_outgoing = adapters.offline_outgoing(candidate)
                    if (
                        copy_outgoing is not None
                        and copy_outgoing[0] == live.outgoing[0]
                        and copy_outgoing[1] != live.outgoing[1]
                    ):
                        raise BackupError(
                            transfer.SupersededBackup(copy_outgoing[0]).public_message
                        )
                    try:
                        transfer.deliver_offline_outgoing(
                            live.owner[0],
                            sequence=live.outgoing[0],
                            data=live.outgoing[1],
                            secret=secret,
                        )
                    except SyncError as error:
                        raise BackupError(error.public_message) from None
                result = _catch_up_candidate(
                    candidate,
                    secret=secret,
                    now=now,
                    through=through,
                    migrate=migrate,
                    catch_up=catch_up,
                )
                if result.lost:
                    numbers = ", ".join(result.lost)
                    raise BackupError(
                        f"Thiếu hoặc không đọc được gói đồng bộ của máy này: {numbers}. "
                        "Google Drive đang tải hoặc thiếu file PV-Chia-khoa thì đợi rồi "
                        "thử lại trước khi bỏ hẳn. "
                        "Nếu các gói này đã mất hẳn, chạy lại lệnh với --give-up."
                    )
                if result.waiting:
                    numbers = ", ".join(result.waiting)
                    raise BackupError(
                        f"Thiếu hoặc chưa xử lý được gói đồng bộ của máy này: {numbers}."
                    )
                if confirm is not None and not confirm(RestoreChoice(found, result.given_up)):
                    return False
                _require_stopped_app()
                adapters.install_restore(candidate, stamp=_local(now).strftime("%Y%m%d-%H%M%S"))
        except OSError, DatabaseError:
            raise BackupError(
                "Không thay được cơ sở dữ liệu; kiểm tra file đang mở và các file before-restore."
            ) from None
    return True
