"""Entry lists and the trash (docs/modules/vault.md → Slices 3 and 6)."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from django.apps import apps
from django.db.models import QuerySet

from apps.vault.models import Entry
from apps.vault.selectors.visibility import (
    PRIMARY_NAME,
    EntryNotFound,
    _with_entry_fields,
    entry_rows,
    in_trash,
    visible,
)
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key


def kind_label(kind: str) -> str:
    try:
        name = str(apps.get_model(kind)._meta.verbose_name)
    except LookupError, ValueError:
        return "Mục"
    return name[:1].upper() + name[1:]


def picker_entries(*, mode: PrivacyMode, exclude_kinds: Sequence[str] = ()) -> list[Entry]:
    rows = entry_rows(Entry.objects.exclude(kind__in=exclude_kinds).order_by("pk"), mode=mode)
    return sorted(
        rows, key=lambda entry: vietnamese_sort_key(getattr(entry, PRIMARY_NAME, None) or "")
    )


def list_entries(
    *, mode: PrivacyMode, tag_ids: Sequence[UUID] = (), only_nsfw: bool = False
) -> QuerySet[Entry]:
    """Entries visible in `mode`, newest first; with `tag_ids`, only entries having all."""
    entries = Entry.objects.order_by("-created_at", "-id")
    return entry_rows(entries, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)


def list_trash(*, mode: PrivacyMode, only_nsfw: bool = False) -> QuerySet[Entry]:
    """Trashed entries visible in `mode`, newest deletion first."""
    entries = Entry.objects.order_by("-deleted_at", "-id")
    return _with_entry_fields(in_trash(entries, mode=mode, only_nsfw=only_nsfw))


def get_entry_or_trashed(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    """An entry, live or in the trash; a hidden or missing one raises the same EntryNotFound."""
    found = Entry.objects.filter(pk=entry_id)
    entry = (visible(found, mode=mode) | in_trash(found, mode=mode)).first()
    if entry is None:
        raise EntryNotFound
    return entry


def get_trashed_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    """A trashed entry; a live, hidden or missing one raises the same EntryNotFound."""
    entries = in_trash(Entry.objects.filter(pk=entry_id), mode=mode)
    entry = _with_entry_fields(entries).first()
    if entry is None:
        raise EntryNotFound
    return entry
