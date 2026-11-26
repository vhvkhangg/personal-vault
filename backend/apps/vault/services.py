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
from django.db.models import Count

from apps.vault import adapters, indexing, internal, reference_loader
from apps.vault.models import (
    NAME_MAX_LENGTH,
    RATING_MAX,
    RATING_MIN,
    REFERENCE_NAME_MAX_LENGTH,
    TAG_NAME_MAX_LENGTH,
    Entry,
    EntryName,
    EntryTag,
    NameLanguage,
    ReferenceItem,
    Tag,
    TagGroup,
)
from apps.vault.selectors import (
    REFERENCE_MODELS,
    ReferenceList,
    VaultError,
    get_entry,
    get_name,
    get_reference,
    get_tag,
    get_trashed_entry,
    in_trash,
)
from apps.vault.sensitivity import PUBLIC_FLAG, effective_sensitivity
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import capitalize_words, has_letter_or_digit, normalize_name


class InvalidRating(VaultError, ValueError):
    """A rating must be a whole number from 1 to 10, or empty."""


def _normalized_if_valid(cleaned: str, *, max_length: int) -> str | None:
    """The normalized form of an already cleaned name, or None when the name has no
    letter or digit or is too long (as typed or normalized). One rule for entry names,
    tag and group names and reference names; each caller raises its own error."""
    normalized = normalize_name(cleaned)
    too_long = max(len(cleaned), len(normalized)) > max_length
    return None if not has_letter_or_digit(normalized) or too_long else normalized


def save_with_stamp(entry: Entry, *, now: datetime, fields: Iterable[str]) -> None:
    """Save the changed `fields` plus a new `updated_at` and `rev`.

    Every update service of every module saves through this, so no update can skip the
    sync revision (docs/sync-backup.md) or the search index, and the returned entry
    carries a current `pv_effective_public` flag; the outbox hooks in here in Phase 5.
    Create services insert with a fresh `rev` (field default), index the new entry once
    (Phase 3 adds a `services.index_entry` entry point for other apps), and return the row
    through the module's selector, which adds the flag.
    """
    entry.updated_at = now
    entry.rev = new_id()
    entry.save(update_fields=[*fields, "updated_at", "rev"])
    indexing.index_entry(entry.pk)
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


# --- trash (docs/modules/vault.md → Slice 6) ------------------------------------------
# Purge is the only hard delete of an entry. The sync tombstone is recorded here when the
# outbox arrives (Phase 5), so no other code may delete entries.


@transaction.atomic
def trash_entry(entry_id: UUID, *, mode: PrivacyMode, now: datetime) -> Entry:
    entry = get_entry(entry_id, mode=mode)  # live only: trashing twice is "not found"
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
    get_trashed_entry(entry_id, mode=mode).delete()


@transaction.atomic
def empty_trash(*, mode: PrivacyMode) -> None:
    """Purge every trashed entry this mode can see; returns nothing, so PUBLIC mode never
    learns how many PRIVATE entries stay behind."""
    in_trash(Entry.objects.all(), mode=mode).delete()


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
    normalized = _normalized_if_valid(cleaned, max_length=NAME_MAX_LENGTH)
    if normalized is None:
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
# Group and tag management (create/rename/delete and the name checks) reads every row,
# so a duplicate error would reveal a private-only tag: these functions refuse to run
# outside PRIVATE mode (`_require_private`). A PUBLIC-mode endpoint for them would need
# the fixed private-entry message for hidden duplicates first (docs/privacy.md).


class InvalidTagName(VaultError, ValueError):
    """A group or tag name needs a letter or digit and at most 100 characters."""


class DuplicateTagName(VaultError):
    """A group with this name, or a tag with this name in the group, already exists."""


class GroupNotEmpty(VaultError):
    """A group that still has tags cannot be deleted."""


class GroupNotFound(VaultError):
    """No group with this id."""


class GroupHasMultiTagEntries(VaultError):
    """A group cannot become single-choice while an entry has several of its tags."""


class PrivateModeRequired(VaultError):
    """Tag and group management works only in PRIVATE mode."""


def _require_private(mode: PrivacyMode) -> None:
    if mode is not PrivacyMode.PRIVATE:
        raise PrivateModeRequired


def _checked(name: str) -> tuple[str, str]:
    """(cleaned, normalized) or InvalidTagName."""
    cleaned = " ".join(unicodedata.normalize("NFC", name).split())
    normalized = _normalized_if_valid(cleaned, max_length=TAG_NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidTagName
    return cleaned, normalized


def clean_group_name(name: str, *, mode: PrivacyMode, exclude_id: UUID | None = None) -> str:
    """The group name as stored; raises if invalid or taken (admin forms use this too)."""
    _require_private(mode)
    cleaned, normalized = _checked(name)
    taken = TagGroup.objects.filter(normalized=normalized)
    if exclude_id is not None:
        taken = taken.exclude(pk=exclude_id)
    if taken.exists():
        raise DuplicateTagName
    return cleaned


def clean_tag_name(
    group_id: UUID, name: str, *, mode: PrivacyMode, exclude_id: UUID | None = None
) -> str:
    """The tag name as stored (word capitals); raises if invalid or taken in the group."""
    _require_private(mode)
    cleaned, normalized = _checked(capitalize_words(name))
    taken = Tag.objects.filter(group_id=group_id, normalized=normalized)
    if exclude_id is not None:
        taken = taken.exclude(pk=exclude_id)
    if taken.exists():
        raise DuplicateTagName
    return cleaned


def group_has_multi_tag_entries(group_id: UUID, *, mode: PrivacyMode) -> bool:
    """Does any entry have two or more tags of this group? (counts every entry)"""
    _require_private(mode)
    return (
        EntryTag.objects.filter(tag__group_id=group_id)
        .values("entry_id")
        .annotate(n=Count("id"))
        .filter(n__gt=1)
        .exists()
    )


def create_group(
    *, mode: PrivacyMode, name: str, single_choice: bool = False, position: int | None = None
) -> TagGroup:
    cleaned = clean_group_name(name, mode=mode)
    if position is None:
        position = TagGroup.objects.count()
    try:
        with transaction.atomic():  # savepoint: a parallel create of the same name
            return TagGroup.objects.create(
                name=cleaned,
                normalized=normalize_name(cleaned),
                single_choice=single_choice,
                position=position,
            )
    except IntegrityError:
        raise DuplicateTagName from None


@transaction.atomic
def update_group(
    group_id: UUID, *, mode: PrivacyMode, name: str, single_choice: bool, position: int
) -> TagGroup:
    _require_private(mode)
    group = TagGroup.objects.filter(pk=group_id).first()
    if group is None:
        raise GroupNotFound
    turning_on = single_choice and not group.single_choice
    if turning_on and group_has_multi_tag_entries(group_id, mode=mode):
        raise GroupHasMultiTagEntries
    group.name = clean_group_name(name, mode=mode, exclude_id=group_id)
    group.normalized = normalize_name(group.name)
    group.single_choice = single_choice
    group.position = position
    try:
        with transaction.atomic():
            group.save()
    except IntegrityError:
        raise DuplicateTagName from None
    return group


@transaction.atomic
def delete_group(group_id: UUID, *, mode: PrivacyMode) -> None:
    _require_private(mode)
    if Tag.objects.filter(group_id=group_id).exists():
        raise GroupNotEmpty
    TagGroup.objects.filter(pk=group_id).delete()


def create_tag(group_id: UUID, *, mode: PrivacyMode, name: str) -> Tag:
    _require_private(mode)
    if not TagGroup.objects.filter(pk=group_id).exists():
        raise GroupNotFound
    cleaned = clean_tag_name(group_id, name, mode=mode)
    try:
        with transaction.atomic():
            return Tag.objects.create(
                group_id=group_id, name=cleaned, normalized=normalize_name(cleaned)
            )
    except IntegrityError:
        raise DuplicateTagName from None


@transaction.atomic
def rename_tag(tag_id: UUID, *, mode: PrivacyMode, name: str) -> Tag:
    _require_private(mode)
    tag = get_tag(tag_id, mode=mode)
    tag.name = clean_tag_name(tag.group_id, name, mode=mode, exclude_id=tag_id)
    tag.normalized = normalize_name(tag.name)
    try:
        with transaction.atomic():
            tag.save(update_fields=["name", "normalized"])
    except IntegrityError:
        raise DuplicateTagName from None
    # The tag's text is in the search document of every entry that has it. No stamp:
    # those entries did not change, so sync sees no write for them.
    for entry_id in internal.entry_ids_with_tag(tag.pk):
        indexing.index_entry(entry_id)
    return tag


@transaction.atomic
def delete_tag(tag_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    """Delete a tag; every entry that had it is untagged and stamped (sync)."""
    _require_private(mode)
    entry_ids = list(EntryTag.objects.filter(tag_id=tag_id).values_list("entry_id", flat=True))
    Tag.objects.filter(pk=tag_id).delete()
    for entry in Entry.objects.filter(pk__in=entry_ids):
        save_with_stamp(entry, now=now, fields=[])


@transaction.atomic
def tag_entry(entry_id: UUID, tag_id: UUID, *, mode: PrivacyMode, now: datetime) -> EntryTag:
    """Put a tag on an entry; in a single-choice group it replaces the entry's tag."""
    entry = get_entry(entry_id, mode=mode)
    tag = get_tag(tag_id, mode=mode)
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


# --- search index (docs/modules/vault.md → Slice 7) -----------------------------------


@transaction.atomic
def rebuild_search_index() -> None:
    indexing.rebuild_index()


# --- reference data (docs/modules/vault.md → Slice 8) ---------------------------------
# Ids resolve through the mode-aware selector, like every service, so owner-added rows
# (Phase 6, owner data) are covered without changing a caller.


class InvalidReferenceName(VaultError, ValueError):
    """A name needs a letter or digit and at most 100 characters."""


def clean_reference_name(text: str) -> str:
    """The name as stored; raises if invalid (admin forms use this too)."""
    cleaned = " ".join(unicodedata.normalize("NFC", text).split())
    if _normalized_if_valid(cleaned, max_length=REFERENCE_NAME_MAX_LENGTH) is None:
        raise InvalidReferenceName
    return cleaned


@transaction.atomic
def load_reference_data() -> None:
    """Insert the rows of `reference_data.json` that are missing; never changes a row."""
    models = {kind.value: model for kind, model in REFERENCE_MODELS.items()}
    reference_loader.insert_missing(models, reference_loader.read_rows())


@transaction.atomic
def rename_reference(
    kind: ReferenceList, item_id: UUID, *, mode: PrivacyMode, name_vi: str, name_en: str
) -> ReferenceItem:
    item = get_reference(kind, item_id, mode=mode)
    item.name_vi, item.name_en = clean_reference_name(name_vi), clean_reference_name(name_en)
    item.save(update_fields=["name_vi", "name_en"])
    return item


@transaction.atomic
def set_reference_common(
    kind: ReferenceList, item_id: UUID, *, mode: PrivacyMode, common: bool
) -> ReferenceItem:
    item = get_reference(kind, item_id, mode=mode)
    item.common = common
    item.save(update_fields=["common"])
    return item
