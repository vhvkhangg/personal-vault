"""Optional guards that refuse trashing or purging an entry (Pattern: Registry).

A module registers a check for its entry kind that raises a `VaultError` when the entry
cannot be deleted. `trash_entry`, `purge_entry`, `empty_trash` and the shared admin kit
ask it.
"""

from collections.abc import Callable
from uuid import UUID

_guards: dict[str, Callable[[UUID], None]] = {}


def register(kind: str, guard: Callable[[UUID], None]) -> None:
    _guards[kind] = guard


def check_delete(kind: str, entry_id: UUID) -> None:
    guard = _guards.get(kind)
    if guard is not None:
        guard(entry_id)
