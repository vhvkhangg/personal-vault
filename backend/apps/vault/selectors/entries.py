"""Entry lists and the trash (docs/modules/vault.md → Slices 3 and 6)."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from django.db.models import QuerySet

from apps.vault.models import Entry
from apps.vault.selectors.tags import _having_tags
from apps.vault.selectors.visibility import EntryNotFound, _with_entry_fields, entry_rows, in_trash
from shared.privacy import PrivacyMode


def list_entries(*, mode: PrivacyMode, tag_ids: Sequence[UUID] = ()) -> QuerySet[Entry]:
    """Entries visible in `mode`, newest first; with `tag_ids`, only entries having all."""
    entries = _having_tags(Entry.objects.order_by("-created_at", "-id"), tag_ids, mode=mode)
    return entry_rows(entries, mode=mode)


def list_trash(*, mode: PrivacyMode) -> QuerySet[Entry]:
    """Trashed entries visible in `mode`, newest deletion first."""
    entries = in_trash(Entry.objects.order_by("-deleted_at", "-id"), mode=mode)
    return _with_entry_fields(entries)


def get_trashed_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    """A trashed entry; a live, hidden or missing one raises the same EntryNotFound."""
    entries = in_trash(Entry.objects.filter(pk=entry_id), mode=mode)
    entry = _with_entry_fields(entries).first()
    if entry is None:
        raise EntryNotFound
    return entry
