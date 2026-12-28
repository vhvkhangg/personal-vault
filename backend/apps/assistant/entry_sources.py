"""Pattern: Registry — feature apps supply their own entry text."""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class EntryText:
    lines: tuple[tuple[str, str], ...]
    review: str
    sections: tuple[tuple[tuple[str, ...], str], ...] = ()


type Source = Callable[[UUID], EntryText | None]
_sources: dict[str, Source] = {}


def register(kind: str, source: Source) -> None:
    _sources[kind] = source


def source_for(kind: str) -> Source | None:
    return _sources.get(kind)


def indexed_kinds() -> tuple[str, ...]:
    return tuple(_sources)
