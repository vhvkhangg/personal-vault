"""Optional guards that refuse trashing, purging or restoring an entry (Pattern: Registry).

A module registers a check for its entry kind that raises a `VaultError` when the entry
cannot be deleted or restored. `trash_entry`, `restore_entry`, `purge_entry`, `empty_trash`
and the shared admin kit ask it.
"""

from collections.abc import Callable
from uuid import UUID

from shared.privacy import PrivacyMode

_guards: dict[str, Callable[[UUID], None]] = {}
_restore_guards: dict[str, Callable[[UUID, PrivacyMode], None]] = {}


def register(kind: str, guard: Callable[[UUID], None]) -> None:
    _guards[kind] = guard


def register_restore(kind: str, guard: Callable[[UUID, PrivacyMode], None]) -> None:
    _restore_guards[kind] = guard


def check_delete(kind: str, entry_id: UUID) -> None:
    guard = _guards.get(kind)
    if guard is not None:
        guard(entry_id)


def check_restore(kind: str, entry_id: UUID, *, mode: PrivacyMode) -> None:
    guard = _restore_guards.get(kind)
    if guard is not None:
        guard(entry_id, mode)
