"""Writes for `sync`: setting up this machine (slice 2), push and pull (slice 3), apply
(slice 4) and resolving conflicts (slice 5).

A package, split by topic; other code imports from here only (`from apps.sync import
services`), never from a submodule.
"""

from apps.sync.services.apply import CannotApply, apply_received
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
    "check_passphrase",
    "keep_here",
    "note_unexpected_failure",
    "pull",
    "push",
    "set_machine_name",
    "set_passphrase",
    "sync_now",
    "take_there",
]
