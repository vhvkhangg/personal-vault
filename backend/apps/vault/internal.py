"""Reads that see every row, PRIVATE and trashed (docs/privacy.md → Sync, backup and
indexing).

Only `vault.indexing` may import it (an allow-list contract in pyproject.toml), and
indexing returns nothing; sync and backup join the list in Phase 5. Selectors, services,
endpoints and every other app read through `selectors`, so nothing here reaches a
response.
"""

from __future__ import annotations

from uuid import UUID

from apps.vault.models import Entry, EntryName, EntryTag, Tag


def entry_or_none(entry_id: UUID) -> Entry | None:
    return Entry.objects.filter(pk=entry_id).first()


def every_entry_id() -> list[UUID]:
    return list(Entry.objects.order_by("pk").values_list("pk", flat=True))


def normalized_names_of(entry_id: UUID) -> list[str]:
    """Primary name first, then the others in the order they were added."""
    names = EntryName.objects.filter(entry_id=entry_id).order_by("-is_primary", "id")
    return list(names.values_list("normalized", flat=True))


def tag_names_of(entry_id: UUID) -> list[str]:
    tags = Tag.objects.filter(entry_tags__entry_id=entry_id).order_by("name")
    return list(tags.values_list("name", flat=True))


def entry_ids_with_tag(tag_id: UUID) -> list[UUID]:
    return list(EntryTag.objects.filter(tag_id=tag_id).values_list("entry_id", flat=True))
