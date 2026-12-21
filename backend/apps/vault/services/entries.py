"""Writes on an entry's shared fields and the trash (docs/modules/vault.md → Slices 3, 6).

Ids are resolved through `selectors.get_entry` (or `get_trashed_entry`) with the
caller's mode, so in PUBLIC mode a hidden entry cannot be changed and looks exactly like
a missing one.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.vault import delete_guards
from apps.vault.hide_guards import pending_hide
from apps.vault.kinds import NO_PUBLIC_PIN, PUBLIC_PIN_RULES
from apps.vault.models import RATING_MAX, RATING_MESSAGE, RATING_MIN, Entry
from apps.vault.selectors import VaultError, get_entry, get_trashed_entry, in_trash
from apps.vault.services.core import (
    PublicModeCanOnlyHide,
    ensure_still_visible,
    refuse_public_pin,
    save_with_stamp,
)
from apps.vault.services.outbox import delete_record
from shared.privacy import PrivacyMode, Sensitivity


class InvalidRating(VaultError, ValueError):
    """A rating must be a whole number from 1 to 10, or empty."""

    public_message = RATING_MESSAGE


class PublicPinNotAllowed(VaultError):
    public_message = "Loại mục này không ghim công khai được."


class UnhideWaitsForHide(VaultError):
    """The requested sensitivity would undo a verified hide waiting for sync."""

    public_message = "Mục này đang chờ lệnh ẩn từ máy kia: đồng bộ xong rồi thử lại."


@transaction.atomic
def set_sensitivity(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    override: Sensitivity | None,
    nsfw: bool,
    now: datetime,
) -> Entry:
    """Change NSFW and the override. In PUBLIC mode only toward hiding (owner,
    2026-11-26): an override to PUBLIC would outrank a module's rule (an account's
    audience) and keep the entry PUBLIC after the owner makes it private there.
    Raise UnhideWaitsForHide when a pending hide would change the requested fields.
    """
    entry = get_entry(entry_id, mode=mode)
    if override == Sensitivity.PUBLIC and PUBLIC_PIN_RULES.get(entry.kind) == NO_PUBLIC_PIN:
        raise PublicPinNotAllowed
    hides = nsfw or override == Sensitivity.PRIVATE
    if mode is PrivacyMode.PRIVATE and not nsfw:
        pending = pending_hide(entry_id)
        if pending is True or (pending is False and not hides):
            raise UnhideWaitsForHide
    if (entry.sensitivity_override, entry.nsfw) == (override, nsfw):
        return entry  # nothing to change: no write, no sync churn
    if mode is not PrivacyMode.PRIVATE and not hides:
        raise PublicModeCanOnlyHide
    refuse_public_pin(mode=mode, current=entry.sensitivity_override, new=override)
    entry.sensitivity_override = override
    entry.nsfw = nsfw
    save_with_stamp(entry, now=now, fields=["sensitivity_override", "nsfw"])
    return entry


@transaction.atomic
def set_rating(entry_id: UUID, *, mode: PrivacyMode, rating: int | None, now: datetime) -> Entry:
    if rating is not None and not RATING_MIN <= rating <= RATING_MAX:
        raise InvalidRating
    entry = get_entry(entry_id, mode=mode)
    if entry.rating == rating:
        return entry  # nothing to change: no write, no sync churn
    entry.rating = rating
    save_with_stamp(entry, now=now, fields=["rating"])
    ensure_still_visible(entry.pk, mode=mode)
    return entry


@transaction.atomic
def set_favorite(entry_id: UUID, *, mode: PrivacyMode, favorite: bool, now: datetime) -> Entry:
    entry = get_entry(entry_id, mode=mode)
    if entry.favorite == favorite:
        return entry  # nothing to change: no write, no sync churn
    entry.favorite = favorite
    save_with_stamp(entry, now=now, fields=["favorite"])
    ensure_still_visible(entry.pk, mode=mode)
    return entry


# --- trash (docs/modules/vault.md → Slice 6) ------------------------------------------
# Purge is the owner-facing hard delete. It records the sync tombstone in the outbox.


@transaction.atomic
def trash_entry(entry_id: UUID, *, mode: PrivacyMode, now: datetime) -> Entry:
    entry = get_entry(entry_id, mode=mode)  # live only: trashing twice is "not found"
    delete_guards.check_delete(entry.kind, entry.pk)
    entry.deleted_at = now
    save_with_stamp(entry, now=now, fields=["deleted_at"])
    return entry


@transaction.atomic
def restore_entry(entry_id: UUID, *, mode: PrivacyMode, now: datetime) -> Entry:
    entry = get_trashed_entry(entry_id, mode=mode)
    entry.deleted_at = None
    save_with_stamp(entry, now=now, fields=["deleted_at"])
    return entry


@transaction.atomic
def purge_entry(entry_id: UUID, *, mode: PrivacyMode) -> None:
    """Delete a trashed entry for good, with its child records (cascade)."""
    entry = get_trashed_entry(entry_id, mode=mode)
    delete_guards.check_delete(entry.kind, entry.pk)
    delete_record(entry)


@transaction.atomic
def empty_trash(*, mode: PrivacyMode) -> None:
    """Purge every trashed entry this mode can see; returns nothing, so PUBLIC mode never
    learns how many PRIVATE entries stay behind."""
    for entry in in_trash(Entry.objects.all(), mode=mode):  # one tombstone each (sync)
        try:
            delete_guards.check_delete(entry.kind, entry.pk)
        except VaultError:
            continue
        delete_record(entry)
