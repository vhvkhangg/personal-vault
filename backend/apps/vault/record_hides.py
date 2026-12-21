"""Record types with their own private flag (Pattern: Registry)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast
from uuid import UUID

from django.db.models import Model


@dataclass(frozen=True)
class RecordHide:
    """How sync reads and enforces the private flag on a non-entry record type."""

    is_private: Callable[[Model], bool]
    mark_row_private: Callable[[Model], None]
    hide_here: Callable[[UUID], bool]


_registry: dict[str, RecordHide] = {}


def register[M: Model](
    entity: str,
    *,
    is_private: Callable[[M], bool],
    mark_row_private: Callable[[M], None],
    hide_here: Callable[[UUID], bool],
) -> None:
    _registry[entity] = RecordHide(
        is_private=cast(Callable[[Model], bool], is_private),
        mark_row_private=cast(Callable[[Model], None], mark_row_private),
        hide_here=hide_here,
    )


def hide_for(entity: str) -> RecordHide | None:
    return _registry.get(entity)
