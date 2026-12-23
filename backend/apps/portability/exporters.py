"""Which modules can be exported, and how each builds its rows.

Pattern: Registry. `portability` never imports a feature app (docs/architecture.md →
Dependencies between apps); each module registers its exporter in `AppConfig.ready()`
and builds its rows from its own selectors with the mode it is given.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Protocol

from apps.vault.selectors import NotFoundError
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key


@dataclass(frozen=True)
class ExportRow:
    cells: tuple[str, ...]  # one text per column, unescaped


class RowSource(Protocol):
    def __call__(self, *, mode: PrivacyMode) -> Iterable[ExportRow]:
        """The live records `mode` may see, one row each."""
        ...


def _primary_name_order(row: ExportRow) -> tuple[object, ...]:
    return vietnamese_sort_key(row.cells[0])


@dataclass(frozen=True)
class Exporter:
    module: str  # the URL key and the file name: "fiction" → fiction.md
    title: str  # the file heading: "Truyện"
    columns: tuple[str, ...]  # Vietnamese headings
    rows: RowSource
    sort_key: Callable[[ExportRow], tuple[object, ...]] | None = _primary_name_order
    # Only the NSFW rows, for the file of the NSFW section: None when the kind cannot be NSFW.
    nsfw_rows: RowSource | None = None

    def in_section(self) -> Exporter:
        """This export as the NSFW section offers it."""
        if self.nsfw_rows is None:
            raise UnknownModule
        return replace(self, title=f"{self.title} (NSFW)", rows=self.nsfw_rows)


class UnknownModule(NotFoundError):
    """No module with this name can be exported (there)."""


class Registry:
    def __init__(self) -> None:
        self._exporters: dict[str, Exporter] = {}

    def register(self, exporter: Exporter) -> None:
        if self._exporters.get(exporter.module) == exporter:
            return  # AppConfig.ready() ran again with the same exporter
        if exporter.module in self._exporters:
            raise ValueError(f"an exporter for {exporter.module!r} is already registered")
        self._exporters[exporter.module] = exporter

    def get(self, module: str) -> Exporter:
        try:
            return self._exporters[module]
        except KeyError:
            raise UnknownModule from None

    def all(self) -> list[Exporter]:
        return sorted(self._exporters.values(), key=lambda exporter: exporter.module)


EXPORTERS = Registry()
register = EXPORTERS.register
