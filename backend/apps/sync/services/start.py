"""What to open at the start: the app or the restore page (docs/modules/sync.md → Restore from the
app (S8), At the start). Looks at the database without Django and changes nothing in it."""

from __future__ import annotations

from datetime import datetime

from apps.sync import adapters
from apps.sync.adapters import LiveDatabase
from apps.sync.services.backup import (
    LOCKED_MESSAGE,
    NoBackupsFound,
    SyncFolderUnreadable,
    error_or_disk_full,
    finish_cut_off_restore,
    list_backups,
    only_program,
)

# A second start, from the first look at the data on. The restore command has its own sentence.
ALREADY_RUNNING_MESSAGE = "Personal Vault hoặc một lần khôi phục đang chạy trên máy này rồi."


def needs_restore_page(*, now: datetime) -> bool:
    """Put right what a cut-off restore left, then whether the restore page opens instead of the
    app. `AppRunning` when another process uses the data: then nothing is touched."""
    with only_program():
        finish_cut_off_restore()
        adapters.clear_backup_staging(now=now)
        return _is_restore_needed()


def _is_restore_needed() -> bool:
    match look_at_database():
        case LiveDatabase.WHOLE:
            return False
        case LiveDatabase.DAMAGED:
            return True
        case LiveDatabase.LOCKED:
            raise error_or_disk_full(LOCKED_MESSAGE)
        case LiveDatabase.NONE:
            return _may_have_backups()


def look_at_database() -> LiveDatabase:
    return adapters.live_database()


def is_disk_nearly_full() -> bool:
    return adapters.is_disk_nearly_full()


def _may_have_backups() -> bool:
    try:
        return bool(list_backups())
    except NoBackupsFound:
        return False  # the first use
    except SyncFolderUnreadable:
        return True  # Google Drive may only not be running yet: the owner decides
