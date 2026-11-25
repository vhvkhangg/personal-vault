"""Extra searchable text per kind (docs/modules/vault.md → Slice 7 → Search sources).

Pattern: Registry — a module adds its text (a summary, notes) with one `register` call
in its `AppConfig.ready()`; `vault.indexing` never changes for a new module. Names and
tag names are indexed for every kind by `vault.indexing` itself.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apps.vault.models import Entry

# A source returns the entry's extra text; it reads only that entry's own records.
Source = Callable[["Entry"], Iterable[str]]

# Tuples, so a saved copy of the registry is never changed by a later `register`.
REGISTRY: dict[str, tuple[Source, ...]] = {}


def register(kind: str, source: Source) -> None:
    REGISTRY[kind] = (*REGISTRY.get(kind, ()), source)


def sources_for(kind: str) -> tuple[Source, ...]:
    return REGISTRY.get(kind, ())
