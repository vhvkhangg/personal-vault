"""Writes shared by every kind of entry (docs/modules/vault.md → Slice 3).

Ids are resolved through `selectors.get_entry` with the caller's mode, so in PUBLIC mode
a hidden entry cannot be changed and looks exactly like a missing one.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.vault.models import RATING_MAX, RATING_MIN, Entry
from apps.vault.selectors import get_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity


class InvalidRating(ValueError):
    """A rating must be a whole number from 1 to 10, or empty."""


def stamp_write(entry: Entry, *, now: datetime) -> None:
    """Mark a write: every write service of every module calls this before saving.

    The new `rev` is what sync compares (docs/sync-backup.md); the outbox hooks in here
    in Phase 5.
    """
    entry.updated_at = now
    entry.rev = new_id()


@transaction.atomic
def set_sensitivity(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    override: Sensitivity | None,
    nsfw: bool,
    now: datetime,
) -> Entry:
    entry = get_entry(entry_id, mode=mode)
    entry.sensitivity_override = override
    entry.nsfw = nsfw
    stamp_write(entry, now=now)
    entry.save(update_fields=["sensitivity_override", "nsfw", "updated_at", "rev"])
    return entry


@transaction.atomic
def set_rating(entry_id: UUID, *, mode: PrivacyMode, rating: int | None, now: datetime) -> Entry:
    if rating is not None and not RATING_MIN <= rating <= RATING_MAX:
        raise InvalidRating
    entry = get_entry(entry_id, mode=mode)
    entry.rating = rating
    stamp_write(entry, now=now)
    entry.save(update_fields=["rating", "updated_at", "rev"])
    return entry


@transaction.atomic
def set_favorite(entry_id: UUID, *, mode: PrivacyMode, favorite: bool, now: datetime) -> Entry:
    entry = get_entry(entry_id, mode=mode)
    entry.favorite = favorite
    stamp_write(entry, now=now)
    entry.save(update_fields=["favorite", "updated_at", "rev"])
    return entry
