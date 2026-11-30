"""What every entry write goes through (docs/modules/vault.md → Slices 3 and 7).

`create_entry` is the one way to insert an entry and `save_with_stamp` the one way to
update it, so no write can skip the sync revision, the search index or the
outbox. `clock` is the one clock of `vault`; tests replace it with a fake.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.vault import indexing
from apps.vault.models import ENTRY_ENTITY, Entry
from apps.vault.selectors import VaultError, visible
from apps.vault.sensitivity import PUBLIC_FLAG, effective_sensitivity
from apps.vault.services.outbox import record_change
from shared.clock import Clock, SystemClock
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import has_letter_or_digit, normalize_name

clock: Clock = SystemClock()


class PrivateRecordNeedsPrivateMode(VaultError):
    """PUBLIC mode never creates, keeps or answers with a PRIVATE record."""

    public_message = "Unlock PRIVATE mode to add or keep a private record."


class PublicModeCanOnlyHide(VaultError):
    """In PUBLIC mode a sensitivity change may only hide the entry (NSFW, or an override
    to PRIVATE); showing it, or pinning it PUBLIC, needs PRIVATE mode."""

    public_message = "In PUBLIC mode an entry can only be hidden; unlock PRIVATE mode to show it."


def refuse_public_pin(
    *, mode: PrivacyMode, current: Sensitivity | str | None, new: Sensitivity | None
) -> None:
    """In PUBLIC mode an override may never newly become PUBLIC (owner, 2026-11-26): it
    would outrank a module's rule (a person's role) and keep the entry visible
    after the owner makes it private there, even when it rides along with NSFW."""
    if mode is not PrivacyMode.PRIVATE and new == Sensitivity.PUBLIC and current != new:
        raise PublicModeCanOnlyHide


def ensure_still_visible(entry_id: UUID, *, mode: PrivacyMode) -> None:
    """End of a write in PUBLIC mode: if the entry is no longer visible (a kind whose
    default reads the field just changed), refuse, so the caller's transaction rolls
    the write back. Hiding on purpose is `set_sensitivity`'s job, not a side effect."""
    if mode is PrivacyMode.PRIVATE:
        return
    if not visible(Entry.objects.filter(pk=entry_id), mode=mode).exists():
        raise PrivateRecordNeedsPrivateMode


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

    Sets `kind` from the model (an entry without it would be PRIVATE, fail-closed, but
    wrongly), `created_at` and `updated_at` from `now` (the caller's clock), and a fresh
    `rev`, and records it in the outbox (a new record). A module's create service calls
    this inside its own transaction, then returns the row through `selectors.entry_rows`.

    `fields` are not checked against the mode: a module's create service resolves every
    related id through its mode-aware selector first (`get_entry` for a series or a
    person, `get_tag`, `get_reference`), so a hidden id answers like a missing one and no
    link to a hidden record is made.
    """
    entry = model.objects.create(kind=model.entry_kind(), created_at=now, updated_at=now, **fields)
    record_change(ENTRY_ENTITY, entry.pk, base_rev=None, rev=entry.rev)
    indexing.index_entry(entry.pk)
    return entry


def save_with_stamp(entry: Entry, *, now: datetime, fields: Iterable[str]) -> None:
    """Save the changed `fields` plus a new `updated_at` and `rev`.

    Every update service of every module saves through this, so no update can skip the
    sync revision (docs/sync-backup.md) or the search index, and the returned entry
    carries a current `pv_effective_public` flag; it records the change in the outbox,
    from the old rev to the new one. Create services use `create_entry` instead.
    """
    base = entry.rev
    entry.updated_at = now
    entry.rev = new_id()
    entry.save(update_fields=[*fields, "updated_at", "rev"])
    record_change(ENTRY_ENTITY, entry.pk, base_rev=base, rev=entry.rev)
    indexing.index_entry(entry.pk)
    # Keep the `pv_effective_public` flag that serialisers read in step with what was just saved.
    setattr(entry, PUBLIC_FLAG, effective_sensitivity(entry) is Sensitivity.PUBLIC)


def bump_rev(entry: Entry) -> None:
    """A new `rev` only, for a write on a link this entry shares with another (a
    relationship): sync sees the change, but `updated_at`, which is shown and orders
    PUBLIC results, never moves because of a change whose other end may be hidden."""
    entry.rev = new_id()
    entry.save(update_fields=["rev"])


@transaction.atomic
def rebuild_search_index() -> None:
    indexing.rebuild_index()
