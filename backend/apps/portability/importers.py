"""Pattern: Registry. Each feature app supplies its own import strategy."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from apps.portability.parse import Cell, KeepUnknown
from apps.vault.selectors import NotFoundError, ReferenceCache
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class Column:
    heading: str
    required: bool
    several: bool
    how: str
    example: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class RowError:
    column: str | None
    message: str


@dataclass(frozen=True)
class CheckedRow:
    values: object  # each importer owns the type it validates and writes
    errors: list[RowError]
    names: list[str]
    references: tuple[UUID, ...] = ()


@dataclass
class ImportContext:
    names_seen: dict[str, str] = field(default_factory=dict)
    people: dict[str, UUID | None] = field(default_factory=dict)
    references: ReferenceCache = field(default_factory=dict, repr=False)


class Check(Protocol):
    def __call__(
        self, cells: Mapping[str, Cell], *, mode: PrivacyMode, context: ImportContext
    ) -> CheckedRow: ...


class Write(Protocol):
    def __call__(
        self, values: object, *, mode: PrivacyMode, now: datetime, context: ImportContext
    ) -> UUID: ...


@dataclass(frozen=True)
class Importer:
    module: str
    title: str
    noun: str
    kind: str
    columns: tuple[Column, ...]
    long_text: str
    keep_unknown: KeepUnknown
    check: Check
    write: Write


class UnknownModule(NotFoundError):
    """No importer for this module."""


class Registry:
    def __init__(self) -> None:
        self._importers: dict[str, Importer] = {}

    def register(self, importer: Importer) -> None:
        if self._importers.get(importer.module) == importer:
            return
        if importer.module in self._importers:
            raise ValueError(f"an importer for {importer.module!r} is already registered")
        self._importers[importer.module] = importer

    def get(self, module: str) -> Importer:
        try:
            return self._importers[module]
        except KeyError:
            raise UnknownModule from None

    def all(self) -> list[Importer]:
        return sorted(self._importers.values(), key=lambda importer: importer.module)


IMPORTERS = Registry()
register = IMPORTERS.register
