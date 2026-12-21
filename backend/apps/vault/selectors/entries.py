"""Entry lists and the trash (docs/modules/vault.md → Slices 3 and 6)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.apps import apps
from django.db.models import QuerySet

from apps.vault.models import Entry
from apps.vault.selectors.visibility import (
    PRIMARY_NAME,
    EntryNotFound,
    _with_entry_fields,
    entry_rows,
    get_entry,
    in_trash,
)
from apps.vault.sensitivity import annotated_sensitivity
from shared.privacy import PrivacyMode, Sensitivity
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


def list_entries(*, mode: PrivacyMode, tag_ids: Sequence[UUID] = ()) -> QuerySet[Entry]:
    """Entries visible in `mode`, newest first; with `tag_ids`, only entries having all."""
    return entry_rows(Entry.objects.order_by("-created_at", "-id"), mode=mode, tag_ids=tag_ids)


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


@dataclass(frozen=True)
class SensitivitySettings:
    nsfw: bool
    override: Sensitivity | None
    sensitivity: Sensitivity


def sensitivity_settings(entry_id: UUID, *, mode: PrivacyMode) -> SensitivitySettings:
    """An entry's stored sensitivity settings and effective sensitivity (PRIVATE mode only)."""
    if mode is not PrivacyMode.PRIVATE:
        raise EntryNotFound
    entry = get_entry(entry_id, mode=mode)
    override = Sensitivity(entry.sensitivity_override) if entry.sensitivity_override else None
    return SensitivitySettings(
        nsfw=entry.nsfw,
        override=override,
        sensitivity=annotated_sensitivity(entry),
    )
