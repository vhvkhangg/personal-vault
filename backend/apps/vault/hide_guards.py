"""Pending privacy constraints registered by installed apps."""

from collections.abc import Callable
from uuid import UUID

# Pattern: Registry. The vault owns the write guard and the source owns its data.
_sources: dict[str, Callable[[UUID], bool | None]] = {}


def register(name: str, source: Callable[[UUID], bool | None]) -> None:
    _sources[name] = source


def pending_hide(entry_id: UUID) -> bool | None:
    flags = [flag for source in _sources.values() if (flag := source(entry_id)) is not None]
    return any(flags) if flags else None
