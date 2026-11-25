"""Reads for `vault`, and the visibility filter every module's selectors start from.

Every function takes the privacy mode keyword-only (docs/privacy.md → Where filtering
happens). Anything other than `PrivacyMode.PRIVATE` is treated as PUBLIC.
"""

from __future__ import annotations

from uuid import UUID

from django.db.models import Model, QuerySet

from apps.vault.models import Entry
from apps.vault.sensitivity import public_entries, with_sensitivity
from shared.privacy import PrivacyMode


class VaultError(Exception):
    """Base of `vault`'s domain errors."""


class EntryNotFound(VaultError):
    """No entry with this id is visible in this mode (missing and hidden look alike)."""

    def __init__(self) -> None:
        super().__init__("Entry not found.")


def visible[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Keep only rows of `Entry` or of a child model that this mode may see.

    Filters by entry id (child rows share their entry's id), so counts, pagination and
    aggregates on the result are filtered too.
    """
    if not issubclass(queryset.model, Entry):
        raise TypeError("visible() is for entries; use visible_children() for child records")
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(pk__in=public_entries().values("pk"))


def visible_children[M: Model](
    queryset: QuerySet[M], *, mode: PrivacyMode, owner: str = "entry"
) -> QuerySet[M]:
    """Keep only child records (not entries themselves) whose owner entry is visible."""
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(**{f"{owner}__in": public_entries().values("pk")})


def list_entries(*, mode: PrivacyMode) -> QuerySet[Entry]:
    return with_sensitivity(visible(Entry.objects.order_by("-created_at", "-id"), mode=mode))


def get_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    entry = with_sensitivity(visible(Entry.objects.filter(pk=entry_id), mode=mode)).first()
    if entry is None:
        raise EntryNotFound
    return entry
