"""Keeps the search documents in step (docs/modules/vault.md → Slice 7 → Index).

`index_entry` is called from `services.save_with_stamp`, which every entry write goes
through, so no write can forget it. It reads through `vault.internal` (every row): the
document of an NSFW or trashed entry exists too, and searches filter it out.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from apps.vault import adapters, index_hooks, internal, search_sources
from apps.vault.models import EntryPiece
from shared.text import normalize_name

_deferred: ContextVar[UUID | None] = ContextVar("vault_deferred_index", default=None)


@contextmanager
def defer_index(entry_id: UUID) -> Iterator[None]:
    """Defer index rebuilds for `entry_id` until this block exits cleanly, then run once."""
    token = _deferred.set(entry_id)
    try:
        yield
    finally:
        _deferred.reset(token)
    index_entry(entry_id)


def index_entry(entry_id: UUID) -> None:
    if _deferred.get() == entry_id:
        return
    entry = internal.entry_or_none(entry_id)
    if entry is None:  # purged: the database trigger already removed its rows
        return
    normalized_names = internal.normalized_names_of(entry_id)
    tags = internal.tag_names_of(entry_id)
    texts = list(tags)
    texts.extend(internal.run_notes_of(entry_id))
    texts.extend(internal.arc_texts_of(entry_id))
    texts.extend(
        text for source in search_sources.sources_for(entry.kind) for text in source(entry)
    )
    other = [normalized for text in texts if (normalized := normalize_name(text))]
    adapters.replace_document(entry_id.hex, names=" ".join(normalized_names), other=" ".join(other))
    hooks = index_hooks.hooks()
    if hooks:
        title = getattr(entry, "index_title", None)
        names = internal.names_of(entry_id)
        indexed = index_hooks.IndexedEntry(
            entry_id,
            entry.kind,
            entry.deleted_at is None,
            entry.nsfw,
            title or "",
            tuple(names[1:] if title is not None else names),
            tuple(tags),
        )
        for hook in hooks:
            hook(indexed)


def rebuild_index() -> None:
    """Every document from scratch (development, or after a change to these rules)."""
    adapters.clear_documents()
    for entry_id in internal.every_entry_id():
        index_entry(entry_id)


def reindex_tag(tag_id: UUID) -> None:
    """Rebuild the document of every entry that has this tag (its name changed)."""
    for entry_id in internal.entry_ids_with_tag(tag_id):
        index_entry(entry_id)


def index_piece(piece: EntryPiece) -> None:
    """Rebuild the document and chunks of the entry this piece belongs to."""
    link = internal.entry_link(type(piece))
    if link is None:
        return
    entry_id: UUID | None = getattr(piece, link, None)
    if entry_id is not None:
        index_entry(entry_id)
