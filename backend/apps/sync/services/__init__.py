"""Writes for `sync`: setting up this machine (slice 2), push and pull (slice 3), apply
(slice 4) and resolving conflicts (slice 5).

A package, split by topic; other code imports from here only (`from apps.sync import
services`), never from a submodule.
"""

from apps.sync.services.apply import CannotApply, apply_received
from apps.sync.services.backup import (
    BackupError,
    BackupFile,
    RestoreChoice,
    backup_if_due,
    backup_now,
    list_backups,
    restore_backup,
    restore_backup_giving_up,
)
from apps.sync.services.lost import AskRefused, ask_resend
from apps.sync.services.resolve import (
    CannotTake,
    ConflictNotFound,
    ConflictStale,
    IncomingRefused,
    ResolveError,
    Seen,
    TakeClash,
    TakeDeleteNotSent,
    TakeLinkDeleted,
    TakeMissingLink,
    keep_here,
    take_there,
)
from apps.sync.services.setup import (
    PASSPHRASE_MIN_LENGTH,
    InvalidMachineName,
    MachineNameLocked,
    PassphraseTooShort,
    SetupError,
    check_passphrase,
    set_machine_name,
    set_passphrase,
)
from apps.sync.services.transfer import (
    NoSyncFolder,
    NotSetUp,
    PassphraseChanged,
    SameMachineName,
    SyncBusy,
    SyncError,
    SyncFolderFailed,
    SyncResult,
    note_unexpected_failure,
    pull,
    push,
    sync_now,
)

__all__ = [
    "PASSPHRASE_MIN_LENGTH",
    "AskRefused",
    "BackupError",
    "BackupFile",
    "CannotApply",
    "CannotTake",
    "ConflictNotFound",
    "ConflictStale",
    "IncomingRefused",
    "InvalidMachineName",
    "MachineNameLocked",
    "NoSyncFolder",
    "NotSetUp",
    "PassphraseChanged",
    "PassphraseTooShort",
    "ResolveError",
    "RestoreChoice",
    "SameMachineName",
    "Seen",
    "SetupError",
    "SyncBusy",
    "SyncError",
    "SyncFolderFailed",
    "SyncResult",
    "TakeClash",
    "TakeDeleteNotSent",
    "TakeLinkDeleted",
    "TakeMissingLink",
    "apply_received",
    "ask_resend",
    "backup_if_due",
    "backup_now",
    "check_passphrase",
    "keep_here",
    "list_backups",
    "note_unexpected_failure",
    "pull",
    "push",
    "restore_backup",
    "restore_backup_giving_up",
    "set_machine_name",
    "set_passphrase",
    "sync_now",
    "take_there",
]
