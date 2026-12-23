"""What every entry write goes through (docs/modules/vault.md → Slices 3 and 7).

`create_entry` is the one way to insert an entry and `save_with_stamp` the one way to
update it, so no write can skip the sync revision, the search index or the
outbox. `clock` is the one clock of `vault`; tests replace it with a fake.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from django.db import transaction

from apps.vault import indexing
from apps.vault.kinds import can_be_nsfw
from apps.vault.models import ENTRY_ENTITY, Entry
from apps.vault.selectors import VaultError
from apps.vault.services.outbox import record_change
from shared.clock import Clock, SystemClock
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.text import has_letter_or_digit, normalize_name

clock: Clock = SystemClock()


class NsfwNeedsPin(VaultError):
    """The NSFW mark is given, set and cleared only with the PIN (docs/privacy.md)."""

    public_message = "Nhập PIN để thêm, đánh dấu hoặc bỏ dấu NSFW."


class KindCannotBeNsfw(VaultError):
    """Only the kinds registered with `can_be_nsfw` can get the mark."""

    public_message = "Chỉ truyện, phim, người, tài khoản và bộ sưu tập đánh dấu NSFW được."


class LinkedToNsfw(VaultError):
    """A link (an account's holder, a film's source) whose present target is NSFW changes
    only with the PIN: without it the owner would replace what the page does not show."""

    # A page made without the PIN is handled without it, so it has to be opened again.
    public_message = "Ô này đang gắn với một mục NSFW. Nhập PIN rồi mở lại trang này để đổi."


def check_link_change(target: Entry | None, *, mode: PrivacyMode) -> None:
    """May the link that now points to `target` point elsewhere?"""
    if target is not None and target.nsfw and mode is not PrivacyMode.PRIVATE:
        raise LinkedToNsfw


def check_nsfw(kind: str, *, mode: PrivacyMode, nsfw: bool) -> None:
    """May an entry of this kind be created with this mark? A module's create service that
    looks something up first calls this before it, so a refusal says nothing else."""
    if not nsfw:
        return
    if mode is not PrivacyMode.PRIVATE:
        raise NsfwNeedsPin
    if not can_be_nsfw(kind):
        raise KindCannotBeNsfw


def normalized_if_valid(cleaned: str, *, max_length: int) -> str | None:
    """The normalized form of an already cleaned name, or None when the name has no
    letter or digit or is too long (as typed or normalized). One rule for entry names,
    tag and group names and reference names; each caller raises its own error."""
    normalized = normalize_name(cleaned)
    too_long = max(len(cleaned), len(normalized)) > max_length
    return None if not has_letter_or_digit(normalized) or too_long else normalized


@transaction.atomic
def create_entry[M: Entry](model: type[M], *, now: datetime, **fields: object) -> M:
    """Insert a module's main record (a child type of `Entry`) and index it once.

    Sets `kind` from the model, `created_at` and `updated_at` from `now` (the caller's
    clock), and a fresh `rev`, and records it in the outbox (a new record). The named-entry
    create path calls this inside its own transaction, then the module returns the row
    through its selector.

    `fields` are not checked against the mode: a module's create service resolves every
    related id through its mode-aware selector first (`get_entry` for a series or a
    person, `get_tag`, `get_reference`), so a hidden id answers like a missing one and no
    link to a hidden record is made.
    """
    entry = model.objects.create(kind=model.entry_kind(), created_at=now, updated_at=now, **fields)
    record_change(ENTRY_ENTITY, entry.pk, base_rev=None, rev=entry.rev)
    indexing.index_entry(entry.pk)
    return entry


@transaction.atomic  # the row, its change and its index together
def save_with_stamp(entry: Entry, *, now: datetime, fields: Iterable[str]) -> None:
    """Save the changed `fields` plus a new `updated_at` and `rev`.

    Every update service of every module saves through this, so no update can skip the
    sync revision (docs/sync-backup.md) or the search index; it records the change in the
    outbox, from the old rev to the new one. Named entries are created through
    `create_named_entry`.
    """
    base = entry.rev
    entry.updated_at = now
    entry.rev = new_id()
    entry.save(update_fields=[*fields, "updated_at", "rev"])
    record_change(ENTRY_ENTITY, entry.pk, base_rev=base, rev=entry.rev)
    indexing.index_entry(entry.pk)


@transaction.atomic
def rebuild_search_index() -> None:
    indexing.rebuild_index()
