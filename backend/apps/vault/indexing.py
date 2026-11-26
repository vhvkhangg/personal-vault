"""Keeps the search documents in step (docs/modules/vault.md → Slice 7 → Index).

`index_entry` is called from `services.save_with_stamp`, which every entry write goes
through, so no write can forget it. It reads through `vault.internal` (every row): the
document of a PRIVATE or trashed entry exists too, and searches filter it out.
"""

from __future__ import annotations

from uuid import UUID

from apps.vault import adapters, internal, search_sources
from shared.text import normalize_name


def index_entry(entry_id: UUID) -> None:
    entry = internal.entry_or_none(entry_id)
    if entry is None:  # purged: the database trigger already removed its rows
        return
    names = internal.normalized_names_of(entry_id)
    texts = internal.tag_names_of(entry_id)
    texts += [text for source in search_sources.sources_for(entry.kind) for text in source(entry)]
    other = [normalized for text in texts if (normalized := normalize_name(text))]
    adapters.replace_document(entry_id.hex, names=" ".join(names), other=" ".join(other))


def rebuild_index() -> None:
    """Every document from scratch (development, or after a change to these rules)."""
    adapters.clear_documents()
    for entry_id in internal.every_entry_id():
        index_entry(entry_id)


def reindex_tag(tag_id: UUID) -> None:
    """Rebuild the document of every entry that has this tag (its name changed)."""
    for entry_id in internal.entry_ids_with_tag(tag_id):
        index_entry(entry_id)
