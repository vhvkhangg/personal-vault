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
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError
from django.db.migrations.loader import MigrationLoader
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, backups
from apps.sync.models import BackupProblem, Machine
from apps.sync.services.transfer import (
    SameMachineName,
    SyncError,
    check_restored_owner,
    claim_backup_owner,
)

logger = logging.getLogger("sync.backup")
_running = threading.Lock()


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


def _problem(kind: BackupProblem) -> BackupError:
    return BackupError(kind.label, problem=kind)


@contextmanager
def _one_backup_operation() -> Iterator[None]:
    if not _running.acquire(blocking=False):
        raise BackupError("Đang sao lưu hoặc khôi phục; thử lại sau ít giây.")
    try:
        yield
    finally:
        _running.release()


def _local(now: datetime) -> datetime:
    return timezone.localtime(now, timezone.get_default_timezone())


def _folder(machine: str) -> adapters.BackupFolder:
    folder = adapters.backup_folder(machine)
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
def _secret() -> str:
    secret = adapters.keys.get()
    if secret is None:
        raise _problem(BackupProblem.NOT_SET_UP)
    return secret


@sensitive_variables()
def _opened(folder: adapters.BackupFolder, name: str, *, secret: str) -> bytes:
    try:
        return gzip.decompress(adapters.unseal(folder.read(name), secret))
    except adapters.CannotOpen, gzip.BadGzipFile, EOFError, zlib.error:
        raise BackupError("Không mở được bản sao lưu: passphrase sai hoặc file hỏng.") from None


@sensitive_variables()
def _seal_copy(machine: Machine, folder: adapters.BackupFolder, name: str, *, secret: str) -> None:
    with TemporaryDirectory(prefix="pv-backup-", dir=settings.DATA_DIR) as directory:
        path = Path(directory) / "copy.sqlite3"
        adapters.database_copy.copy_to(path)
        if not adapters.database_copy.is_intact(path):
            raise _problem(BackupProblem.DAMAGED_COPY)
        if adapters.backup_owner(path) != (machine.name, machine.machine_id):
            raise _problem(BackupProblem.CHECK_FAILED)
        try:
            claim_backup_owner(machine, secret=secret)
        except SyncError as error:
            raise BackupError(error.public_message, problem=BackupProblem.FOLDER) from None
        data = path.read_bytes()
        sealed = adapters.seal(gzip.compress(data), secret)
        try:
            folder.write_new(name, sealed)
        except FileExistsError:
            raise BackupError("Bản sao lưu cùng giây đã tồn tại; thử lại sau ít giây.") from None
        except OSError:
            raise _problem(BackupProblem.FOLDER) from None
        try:
            matches = (
                hashlib.sha256(data).digest()
                == hashlib.sha256(_opened(folder, name, secret=secret)).digest()
            )
        except BackupError, OSError:
            matches = False
        if not matches:
            raise _problem(BackupProblem.CHECK_FAILED)


@sensitive_variables()
def _prune(
    folder: adapters.BackupFolder, *, keep: str, owner: adapters.BackupOwner, secret: str
) -> None:
    names = folder.names()
    if not backups.to_delete(names, machine=owner[0]):
        return
    # Drive can deliver a backup before its machine's marker. A same-named
    # machine's file must neither be removed nor take a retention slot.
    owned = [keep]
    with TemporaryDirectory(prefix="pv-prune-", dir=settings.DATA_DIR) as directory:
        copy = Path(directory) / "copy.sqlite3"
        for name in names:
            parsed = backups.parse_backup_name(name)
            if name == keep or parsed is None or parsed[0] != owner[0]:
                continue
            try:
                copy.write_bytes(_opened(folder, name, secret=secret))
                found = adapters.backup_owner(copy)
            except BackupError, FileNotFoundError, sqlite3.DatabaseError, ValueError:
                continue
            if found == owner:
                owned.append(name)
    for old in backups.to_delete(owned, machine=owner[0]):
        if old != keep:
            folder.delete(old)


def _keep_problem(machine: Machine, problem: BackupProblem, *, now: datetime) -> None:
    Machine.objects.filter(pk=machine.pk).update(backup_problem=problem, backup_problem_at=now)


@sensitive_variables()
def _backup(machine: Machine, *, now: datetime) -> str:
    try:
        secret = _secret()
        folder = _folder(machine.name)
        name = backups.backup_name(machine.name, _local(now))
        _seal_copy(machine, folder, name, secret=secret)
        Machine.objects.filter(pk=machine.pk).update(
            last_backup_at=now, last_backup_name=name, backup_problem="", backup_problem_at=None
        )
        try:
            _prune(folder, keep=name, owner=(machine.name, machine.machine_id), secret=secret)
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
def _check_schema(path: Path, *, owner: adapters.BackupOwner, secret: str) -> None:
    if not adapters.database_copy.is_intact(path):
        raise _problem(BackupProblem.DAMAGED_COPY)
    try:
        machine, local_id = owner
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


@sensitive_variables()
def restore_backup(
    name: str, *, now: datetime, confirm: Callable[[BackupFile], bool] | None = None
) -> bool:
    with _one_backup_operation():
        _require_stopped_app()
        owner = adapters.offline_machine()
        if owner is None:
            raise _problem(BackupProblem.NOT_SET_UP)
        secret = _secret()
        folder = _folder(owner[0])
        try:
            found = _file(folder, name)
            data = _opened(folder, name, secret=secret)
        except OSError:
            raise BackupError("Không đọc được file sao lưu đã chọn.") from None
        try:
            with TemporaryDirectory(prefix="pv-restore-", dir=settings.DATA_DIR) as directory:
                candidate = Path(directory) / "copy.sqlite3"
                candidate.write_bytes(data)
                _check_schema(candidate, owner=owner, secret=secret)
                if confirm is not None and not confirm(found):
                    return False
                _require_stopped_app()
                adapters.install_restore(candidate, stamp=_local(now).strftime("%Y%m%d-%H%M%S"))
        except OSError, DatabaseError:
            raise BackupError(
                "Không thay được cơ sở dữ liệu; kiểm tra file đang mở và các file before-restore."
            ) from None
    return True
