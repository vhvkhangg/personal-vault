"""Writes shared by every kind of entry (docs/modules/vault.md → Slice 3).

Ids are resolved through `selectors.get_entry` with the caller's mode, so in PUBLIC mode
a hidden entry cannot be changed and looks exactly like a missing one.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.vault import adapters
from apps.vault.models import (
    NAME_MAX_LENGTH,
    RATING_MAX,
    RATING_MIN,
    TAG_NAME_MAX_LENGTH,
    Entry,
    EntryName,
    EntryTag,
    NameLanguage,
    Tag,
    TagGroup,
)
from apps.vault.selectors import VaultError, get_entry, get_name
from apps.vault.sensitivity import PUBLIC_FLAG, effective_sensitivity
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import capitalize_words, has_letter_or_digit, normalize_name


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


# --- names (docs/modules/vault.md → Slice 4) ------------------------------------------


class InvalidName(VaultError, ValueError):
    """A name must contain a letter or digit and be at most 500 characters."""


class DuplicateName(VaultError):
    """This entry already has that name (compared normalised)."""


def _make_primary(name: EntryName) -> None:
    # Clear the old primary first: the database allows one primary per entry.
    EntryName.objects.filter(entry_id=name.entry_id, is_primary=True).exclude(pk=name.pk).update(
        is_primary=False
    )
    EntryName.objects.filter(pk=name.pk).update(is_primary=True)
    name.is_primary = True


@transaction.atomic
def add_name(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    text: str,
    language: NameLanguage,
    primary: bool,
    now: datetime,
) -> EntryName:
    entry = get_entry(entry_id, mode=mode)
    cleaned = unicodedata.normalize("NFC", text).strip()
    normalized = normalize_name(cleaned)
    too_long = max(len(cleaned), len(normalized)) > NAME_MAX_LENGTH
    if not has_letter_or_digit(normalized) or too_long:
        raise InvalidName
    first = not EntryName.objects.filter(entry=entry).exists()
    try:
        with transaction.atomic():  # savepoint: a parallel add of the same name
            name = EntryName.objects.create(
                entry=entry, text=cleaned, language=language, normalized=normalized
            )
    except IntegrityError:
        raise DuplicateName from None
    if primary or first:
        _make_primary(name)
    adapters.index_name(name.pk.hex, normalized)
    save_with_stamp(entry, now=now, fields=[])
    return name


@transaction.atomic
def remove_name(name_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    name = get_name(name_id, mode=mode)
    entry = name.entry
    name.delete()  # a database trigger removes its search-index rows
    if name.is_primary:
        successor = EntryName.objects.filter(entry=entry).order_by("id").first()
        if successor is not None:
            _make_primary(successor)
    save_with_stamp(entry, now=now, fields=[])


@transaction.atomic
def set_primary_name(name_id: UUID, *, mode: PrivacyMode, now: datetime) -> EntryName:
    name = get_name(name_id, mode=mode)
    if not name.is_primary:  # no write (and no sync churn) when nothing changes
        _make_primary(name)
        save_with_stamp(name.entry, now=now, fields=[])
    return name


# --- tags (docs/modules/vault.md → Slice 5) -------------------------------------------


class InvalidTagName(VaultError, ValueError):
    """A group or tag name needs a letter or digit and at most 100 characters."""


class DuplicateTagName(VaultError):
    """A group with this name, or a tag with this name in the group, already exists."""


class GroupNotEmpty(VaultError):
    """A group that still has tags cannot be deleted."""


class TagNotFound(VaultError):
    """No tag or group with this id."""


def _checked(name: str) -> tuple[str, str]:
    """(cleaned, normalized) or InvalidTagName."""
    cleaned = " ".join(unicodedata.normalize("NFC", name).split())
    normalized = normalize_name(cleaned)
    if not has_letter_or_digit(normalized) or len(cleaned) > TAG_NAME_MAX_LENGTH:
        raise InvalidTagName
    return cleaned, normalized


def clean_group_name(name: str, *, exclude_id: UUID | None = None) -> str:
    """The group name as stored; raises if invalid or taken (admin forms use this too)."""
    cleaned, normalized = _checked(name)
    taken = TagGroup.objects.filter(normalized=normalized)
    if exclude_id is not None:
        taken = taken.exclude(pk=exclude_id)
    if taken.exists():
        raise DuplicateTagName
    return cleaned


def clean_tag_name(group_id: UUID, name: str, *, exclude_id: UUID | None = None) -> str:
    """The tag name as stored (word capitals); raises if invalid or taken in the group."""
    cleaned, normalized = _checked(capitalize_words(name))
    taken = Tag.objects.filter(group_id=group_id, normalized=normalized)
    if exclude_id is not None:
        taken = taken.exclude(pk=exclude_id)
    if taken.exists():
        raise DuplicateTagName
    return cleaned


def create_group(
    *, name: str, single_choice: bool = False, position: int | None = None
) -> TagGroup:
    cleaned = clean_group_name(name)
    if position is None:
        position = TagGroup.objects.count()
    return TagGroup.objects.create(
        name=cleaned,
        normalized=normalize_name(cleaned),
        single_choice=single_choice,
        position=position,
    )


def update_group(group_id: UUID, *, name: str, single_choice: bool, position: int) -> TagGroup:
    group = TagGroup.objects.filter(pk=group_id).first()
    if group is None:
        raise TagNotFound
    group.name = clean_group_name(name, exclude_id=group_id)
    group.normalized = normalize_name(group.name)
    group.single_choice = single_choice
    group.position = position
    group.save()
    return group


def delete_group(group_id: UUID) -> None:
    if Tag.objects.filter(group_id=group_id).exists():
        raise GroupNotEmpty
    TagGroup.objects.filter(pk=group_id).delete()


def create_tag(group_id: UUID, *, name: str) -> Tag:
    if not TagGroup.objects.filter(pk=group_id).exists():
        raise TagNotFound
    cleaned = clean_tag_name(group_id, name)
    try:
        with transaction.atomic():
            return Tag.objects.create(
                group_id=group_id, name=cleaned, normalized=normalize_name(cleaned)
            )
    except IntegrityError:
        raise DuplicateTagName from None


def rename_tag(tag_id: UUID, *, name: str) -> Tag:
    tag = Tag.objects.filter(pk=tag_id).first()
    if tag is None:
        raise TagNotFound
    tag.name = clean_tag_name(tag.group_id, name, exclude_id=tag_id)
    tag.normalized = normalize_name(tag.name)
    tag.save(update_fields=["name", "normalized"])
    return tag


@transaction.atomic
def delete_tag(tag_id: UUID, *, now: datetime) -> None:
    """Delete a tag; every entry that had it is untagged and stamped (sync)."""
    entry_ids = list(EntryTag.objects.filter(tag_id=tag_id).values_list("entry_id", flat=True))
    Tag.objects.filter(pk=tag_id).delete()
    for entry in Entry.objects.filter(pk__in=entry_ids):
        save_with_stamp(entry, now=now, fields=[])


@transaction.atomic
def tag_entry(entry_id: UUID, tag_id: UUID, *, mode: PrivacyMode, now: datetime) -> EntryTag:
    """Put a tag on an entry; in a single-choice group it replaces the entry's tag."""
    entry = get_entry(entry_id, mode=mode)
    tag = Tag.objects.select_related("group").filter(pk=tag_id).first()
    if tag is None:
        raise TagNotFound
    existing = EntryTag.objects.filter(entry=entry, tag=tag).first()
    if existing is not None:
        return existing
    if tag.group.single_choice:
        EntryTag.objects.filter(entry=entry, tag__group=tag.group).delete()
    link = EntryTag.objects.create(entry=entry, tag=tag)
    save_with_stamp(entry, now=now, fields=[])
    return link


@transaction.atomic
def untag_entry(entry_id: UUID, tag_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    entry = get_entry(entry_id, mode=mode)
    deleted, _ = EntryTag.objects.filter(entry=entry, tag_id=tag_id).delete()
    if deleted:
        save_with_stamp(entry, now=now, fields=[])
