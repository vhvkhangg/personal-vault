"""Writes shared by every kind of entry (docs/modules/vault.md → Slice 3).

Ids are resolved through `selectors.get_entry` with the caller's mode, so in PUBLIC mode
a hidden entry cannot be changed and looks exactly like a missing one.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.vault.models import RATING_MAX, RATING_MIN, Entry
from apps.vault.selectors import VaultError, get_entry
from apps.vault.sensitivity import PUBLIC_FLAG, effective_sensitivity
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity


class InvalidRating(VaultError, ValueError):
    """A rating must be a whole number from 1 to 10, or empty."""


def save_with_stamp(entry: Entry, *, now: datetime, fields: Iterable[str]) -> None:
    """Save the changed `fields` plus a new `updated_at` and `rev`.

    Every update service of every module saves through this, so no update can skip the
    sync revision (docs/sync-backup.md) and the returned entry carries a current
    `pv_effective_public` flag; the outbox hooks in here in Phase 5. Create services
    insert with a fresh `rev` (field default) and return the row through the module's
    selector, which adds the flag.
    """
    entry.updated_at = now
    entry.rev = new_id()
    entry.save(update_fields=[*fields, "updated_at", "rev"])
    # Keep the `pv_effective_public` flag that serialisers read in step with what was just saved.
    setattr(entry, PUBLIC_FLAG, effective_sensitivity(entry) is Sensitivity.PUBLIC)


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
    save_with_stamp(entry, now=now, fields=["sensitivity_override", "nsfw"])
    return entry


@transaction.atomic
def set_rating(entry_id: UUID, *, mode: PrivacyMode, rating: int | None, now: datetime) -> Entry:
    if rating is not None and not RATING_MIN <= rating <= RATING_MAX:
        raise InvalidRating
    entry = get_entry(entry_id, mode=mode)
    entry.rating = rating
    save_with_stamp(entry, now=now, fields=["rating"])
    return entry


@transaction.atomic
def set_favorite(entry_id: UUID, *, mode: PrivacyMode, favorite: bool, now: datetime) -> Entry:
    entry = get_entry(entry_id, mode=mode)
    entry.favorite = favorite
    save_with_stamp(entry, now=now, fields=["favorite"])
    return entry
