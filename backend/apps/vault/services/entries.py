"""Writes on an entry's shared fields and the trash (docs/modules/vault.md → Slices 3, 6).

Ids are resolved through `selectors.get_entry` (or its variants for the trash) with the
caller's mode, so in PUBLIC mode a hidden entry cannot be changed and looks exactly like
a missing one.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.vault import delete_guards, mark_hooks
from apps.vault.models import RATING_MAX, RATING_MESSAGE, RATING_MIN, Entry
from apps.vault.selectors import (
    VaultError,
    get_entry,
    get_entry_or_trashed,
    get_trashed_entry,
    in_trash,
)
from apps.vault.services.core import NsfwNeedsPin, check_nsfw, save_with_stamp
from apps.vault.services.outbox import delete_record
from shared.privacy import PrivacyMode


class InvalidRating(VaultError, ValueError):
    """A rating must be a whole number from 1 to 10, or empty."""

    public_message = RATING_MESSAGE


def follow_new_mark(entry_id: UUID, *, mode: PrivacyMode, nsfw: bool) -> list[str]:
    """What the modules do just before an entry's mark changes (`mark_hooks`), as sentences for
    the owner; nothing when it stays. For every write that brings a mark: by hand, and a version
    mixed in a conflict, whose entry may be in the trash here."""
    entry = get_entry_or_trashed(entry_id, mode=mode)
    if entry.nsfw == nsfw:
        return []
    if mode is not PrivacyMode.PRIVATE:
        raise NsfwNeedsPin
    check_nsfw(entry.kind, mode=mode, nsfw=nsfw)
    return mark_hooks.before_mark(entry, nsfw=nsfw)


@transaction.atomic
def set_nsfw_with_notes(
    entry_id: UUID, *, mode: PrivacyMode, nsfw: bool, now: datetime
) -> tuple[Entry, list[str]]:
    """Mark an entry NSFW or take the mark off, only with the PIN. Taking it off works for
    any kind; a hidden id is "not found" before the PIN is asked for. Also returns what
    the modules did because of it (`mark_hooks`), as sentences for the owner."""
    entry = get_entry(entry_id, mode=mode)
    if mode is not PrivacyMode.PRIVATE:
        raise NsfwNeedsPin
    check_nsfw(entry.kind, mode=mode, nsfw=nsfw)
    if entry.nsfw == nsfw:
        return entry, []  # nothing to change: no write, no sync churn
    notes = follow_new_mark(entry_id, mode=mode, nsfw=nsfw)
    entry.nsfw = nsfw
    save_with_stamp(entry, now=now, fields=["nsfw"])
    return entry, notes


def set_nsfw(entry_id: UUID, *, mode: PrivacyMode, nsfw: bool, now: datetime) -> Entry:
    return set_nsfw_with_notes(entry_id, mode=mode, nsfw=nsfw, now=now)[0]


@transaction.atomic
def set_rating(entry_id: UUID, *, mode: PrivacyMode, rating: int | None, now: datetime) -> Entry:
    if rating is not None and not RATING_MIN <= rating <= RATING_MAX:
        raise InvalidRating
    entry = get_entry(entry_id, mode=mode)
    if entry.rating == rating:
        return entry  # nothing to change: no write, no sync churn
    entry.rating = rating
    save_with_stamp(entry, now=now, fields=["rating"])
    return entry


@transaction.atomic
def set_favorite(entry_id: UUID, *, mode: PrivacyMode, favorite: bool, now: datetime) -> Entry:
    entry = get_entry(entry_id, mode=mode)
    if entry.favorite == favorite:
        return entry  # nothing to change: no write, no sync churn
    entry.favorite = favorite
    save_with_stamp(entry, now=now, fields=["favorite"])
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
    delete_guards.check_restore(entry.kind, entry.pk, mode=mode)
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
def empty_trash(*, mode: PrivacyMode, only_nsfw: bool = False) -> int:
    """Purge every trashed entry this mode can see, or only the NSFW ones (the NSFW section).

    Returns how many visible entries `delete_guards` refused (never counting hidden rows).
    The API endpoint ignores this number and returns 204.
    """
    # one tombstone each (sync)
    refused = 0
    for entry in in_trash(Entry.objects.all(), mode=mode, only_nsfw=only_nsfw):
        try:
            delete_guards.check_delete(entry.kind, entry.pk)
        except VaultError:
            refused += 1
            continue
        delete_record(entry)
    return refused
