"""Reads of the outbox (docs/modules/sync.md → Slice 1). A change names records by id only,
but those ids include PRIVATE ones, so only PRIVATE mode lists them (admin)."""

from __future__ import annotations

from django.db.models import QuerySet

from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode


def list_changes(*, mode: PrivacyMode) -> QuerySet[SyncChange]:
    """Every change, newest first, in PRIVATE mode; none otherwise (fail-closed)."""
    if mode is not PrivacyMode.PRIVATE:
        return SyncChange.objects.none()
    return SyncChange.objects.order_by("-id")
