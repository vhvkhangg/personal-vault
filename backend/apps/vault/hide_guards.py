"""Pending privacy constraints registered by installed apps."""

from collections.abc import Callable
from uuid import UUID

from apps.vault.models import ENTRY_ENTITY

# Pattern: Registry. The vault owns the write guard and the source owns its data.
_sources: dict[str, Callable[[str, UUID], bool | None]] = {}


def register(name: str, source: Callable[[str, UUID], bool | None]) -> None:
    _sources[name] = source


def pending_hide(record_id: UUID, *, entity: str = ENTRY_ENTITY) -> bool | None:
    flags = [
        flag for source in _sources.values() if (flag := source(entity, record_id)) is not None
    ]
    return any(flags) if flags else None
