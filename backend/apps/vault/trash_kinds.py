"""Kinds of record that appear on the admin "Thùng rác" page (Pattern: Registry).

`vault` registers entries itself (`EntryTrashKind`). Another module with a trash of its own
(pictures: docs/modules/media.md → In the trash) registers its kind in `AppConfig.ready()`;
`vault` imports no other app. Every operation takes `mode` explicitly.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from django.db import transaction

from apps.vault import selectors, services
from apps.vault.models import Entry
from apps.vault.selectors import PRIMARY_NAME, EntryNotFound
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

ENTRY_TRASH_KEY = "entry"
NAMELESS_LABEL = "—"


@dataclass(frozen=True, slots=True)
class TrashLine:
    """One row shown on the "Thùng rác" page."""

    source: str
    id: UUID
    name: str
    kind_label: str
    deleted_at: datetime
    token: str
    small_url: str | None = None


@dataclass(frozen=True, slots=True)
class TrashSummary:
    """Count and state token across all trashed rows of a kind (or of all kinds)."""

    count: int
    token: str


@dataclass(frozen=True, slots=True)
class TrashPage:
    """One merged page of lines across every registered kind."""

    lines: tuple[TrashLine, ...]
    total: int
    page: int
    total_pages: int


@dataclass(frozen=True, slots=True)
class DeleteTexts:
    """Words a module with external files adds to the trash page's delete questions."""

    item_question: str | None = None
    entry_clause: str | None = None
    empty_clause: str | None = None


class TrashKind(Protocol):
    """Contract implemented by each kind of record that has a trash."""

    key: str
    delete_texts: DeleteTexts | None

    def present_kinds(self, *, mode: PrivacyMode) -> Sequence[tuple[str, str]]: ...

    def count(self, *, mode: PrivacyMode, kind: str | None = None) -> int: ...

    def list_lines(
        self, *, mode: PrivacyMode, limit: int, kind: str | None = None
    ) -> list[TrashLine]: ...

    def get_line(self, item_id: UUID, *, mode: PrivacyMode) -> TrashLine | None: ...

    def purge_token(self, item_id: UUID, *, mode: PrivacyMode) -> str | None: ...

    def summary(self, *, mode: PrivacyMode) -> TrashSummary: ...

    def restore(self, item_id: UUID, *, mode: PrivacyMode, now: datetime) -> None: ...

    def purge(self, item_id: UUID, *, mode: PrivacyMode) -> None: ...

    def empty(self, *, mode: PrivacyMode, only_nsfw: bool = False) -> int: ...


_REGISTRY: dict[str, TrashKind] = {}


def register(kind: TrashKind) -> None:
    """Register a trash source by its unique `key` (idempotent for the same class)."""
    if not kind.key:
        raise ValueError("TrashKind.key must not be empty")
    existing = _REGISTRY.get(kind.key)
    if existing is not None and type(existing) is not type(kind):
        raise ValueError(f"Trash kind {kind.key!r} is already registered")
    _REGISTRY[kind.key] = kind


def all_kinds() -> tuple[TrashKind, ...]:
    """Every registered trash kind in deterministic key order."""
    return tuple(_REGISTRY[key] for key in sorted(_REGISTRY))


def get_kind(key: str) -> TrashKind | None:
    return _REGISTRY.get(key)


def item_delete_question(source: str) -> str | None:
    """Custom confirmation question for deleting one item of `source`, if any."""
    kind = get_kind(source)
    if kind is None or kind.delete_texts is None:
        return None
    return kind.delete_texts.item_question


def entry_delete_clauses() -> tuple[str, ...]:
    """Extra clauses registered kinds add to an entry's permanent-delete question."""
    return tuple(
        kind.delete_texts.entry_clause
        for kind in all_kinds()
        if kind.delete_texts is not None and kind.delete_texts.entry_clause
    )


def empty_delete_clauses() -> tuple[str, ...]:
    """Extra clauses registered kinds add to the empty-all permanent-delete question."""
    return tuple(
        kind.delete_texts.empty_clause
        for kind in all_kinds()
        if kind.delete_texts is not None and kind.delete_texts.empty_clause
    )


def present_kinds(*, mode: PrivacyMode) -> list[tuple[str, str]]:
    """Distinct `(value, label)` choices for "Loại" that actually have rows in `mode`."""
    choices: dict[str, str] = {}
    for source in all_kinds():
        for value, label in source.present_kinds(mode=mode):
            if value:
                choices[value] = label
    return sorted(
        choices.items(),
        key=lambda pair: (vietnamese_sort_key(pair[1]), pair[0]),
    )


def page_lines(
    *,
    mode: PrivacyMode,
    page: int,
    kind: str | None = None,
    page_size: int = 100,
) -> TrashPage:
    """Merge lines from every kind without reading beyond the end of the asked page."""
    sources = all_kinds()
    total = sum(source.count(mode=mode, kind=kind) for source in sources)
    total_pages = max(1, (total + page_size - 1) // page_size)
    current = min(max(page, 1), total_pages)
    start = (current - 1) * page_size
    end = current * page_size
    candidates = [
        line for source in sources for line in source.list_lines(mode=mode, limit=end, kind=kind)
    ]
    candidates.sort(key=lambda line: (line.deleted_at, line.id), reverse=True)
    return TrashPage(
        lines=tuple(candidates[start:end]),
        total=total,
        page=current,
        total_pages=total_pages,
    )


def combined_summary(*, mode: PrivacyMode) -> TrashSummary:
    """Total count and combined stale-state token across every registered kind in `mode`."""
    total = 0
    parts: list[tuple[str, int, str]] = []
    for source in all_kinds():
        part = source.summary(mode=mode)
        total += part.count
        parts.append((source.key, part.count, part.token))
    return TrashSummary(count=total, token=selectors.state_token(parts))


@transaction.atomic
def empty_trash(*, mode: PrivacyMode, only_nsfw: bool = False) -> int:
    """Purge every trashed item across all registered kinds visible in `mode` (or only NSFW).

    Returns how many visible items delete guards refused.
    """
    return sum(source.empty(mode=mode, only_nsfw=only_nsfw) for source in all_kinds())


class EntryTrashKind:
    """Entries in the trash, backed by `vault.selectors` and `vault.services`."""

    key = ENTRY_TRASH_KEY
    delete_texts: DeleteTexts | None = None

    def _line(self, entry: Entry) -> TrashLine:
        if entry.deleted_at is None:
            raise RuntimeError("Trashed entry is missing deleted_at")
        name = str(getattr(entry, PRIMARY_NAME, None) or NAMELESS_LABEL)
        return TrashLine(
            source=self.key,
            id=entry.pk,
            name=name,
            kind_label=selectors.kind_label(entry.kind),
            deleted_at=entry.deleted_at,
            token=selectors.record_token((entry,)),
        )

    def present_kinds(self, *, mode: PrivacyMode) -> Sequence[tuple[str, str]]:
        return [
            (kind, selectors.kind_label(kind)) for kind in selectors.trash_entry_kinds(mode=mode)
        ]

    def count(self, *, mode: PrivacyMode, kind: str | None = None) -> int:
        return selectors.count_trash(mode=mode, kind=kind)

    def list_lines(
        self, *, mode: PrivacyMode, limit: int, kind: str | None = None
    ) -> list[TrashLine]:
        rows = selectors.list_trash(mode=mode, kind=kind)[:limit]
        return [self._line(entry) for entry in rows]

    def get_line(self, item_id: UUID, *, mode: PrivacyMode) -> TrashLine | None:
        try:
            entry = selectors.get_trashed_entry(item_id, mode=mode)
        except EntryNotFound:
            return None
        return self._line(entry)

    def purge_token(self, item_id: UUID, *, mode: PrivacyMode) -> str | None:
        try:
            entry = selectors.get_trashed_entry(item_id, mode=mode)
        except EntryNotFound:
            return None
        return selectors.entry_purge_token(entry, mode=mode)

    def summary(self, *, mode: PrivacyMode) -> TrashSummary:
        count, token = selectors.trash_entries_summary(mode=mode)
        return TrashSummary(count=count, token=token)

    def restore(self, item_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
        services.restore_entry(item_id, mode=mode, now=now)

    def purge(self, item_id: UUID, *, mode: PrivacyMode) -> None:
        services.purge_entry(item_id, mode=mode)

    def empty(self, *, mode: PrivacyMode, only_nsfw: bool = False) -> int:
        return services.empty_trash(mode=mode, only_nsfw=only_nsfw)


def register_entries_trash() -> None:
    register(EntryTrashKind())
