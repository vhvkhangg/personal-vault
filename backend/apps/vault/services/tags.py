"""Tag groups, tags and tagging (docs/modules/vault.md → Slice 5)."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Count

from apps.vault import indexing
from apps.vault.models import TAG_NAME_MAX_LENGTH, Entry, EntryTag, Tag, TagGroup
from apps.vault.selectors import NotFoundError, VaultError, get_entry, get_tag, list_entry_tags
from apps.vault.services.core import ensure_still_visible, normalized_if_valid, save_with_stamp
from apps.vault.services.outbox import delete_record, insert_record, save_record
from shared.privacy import PrivacyMode
from shared.text import capitalize_words, normalize_name

# Group and tag management (create/rename/delete and the name checks) reads every row,
# so a duplicate error would reveal a private-only tag: these functions refuse to run
# outside PRIVATE mode (`_require_private`). A PUBLIC-mode endpoint for them would need
# the fixed private-entry message for hidden duplicates first (docs/privacy.md).


class InvalidTagName(VaultError, ValueError):
    """A group or tag name needs a letter or digit and at most 100 characters."""

    public_message = "Tên nhóm hoặc tag cần có chữ hoặc số, tối đa 100 ký tự."


class DuplicateTagName(VaultError):
    """A group with this name, or a tag with this name in the group, already exists."""

    public_message = "Đã có nhóm tên này, hoặc trong nhóm đã có tag tên này."


class GroupNotEmpty(VaultError):
    """A group that still has tags cannot be deleted."""

    public_message = "Nhóm còn tag nên chưa xóa được: xóa các tag của nhóm trước."


class GroupNotFound(NotFoundError):
    """No group with this id."""


class GroupHasMultiTagEntries(VaultError):
    """A group cannot become single-choice while an entry has several of its tags."""

    public_message = (
        "Chưa đặt được “Chỉ chọn một”: có mục đang mang nhiều tag của nhóm này. Bỏ bớt tag ở "
        "các mục đó trước."
    )


class PrivateModeRequired(VaultError):
    """Tag and group management works only in PRIVATE mode."""

    public_message = "Quản lý tag và nhóm tag chỉ làm được ở chế độ riêng tư (PIN)."


class OneTagPerGroup(VaultError):
    public_message = "Nhóm tag chỉ chọn một (như Kết thúc) chỉ nhận một tag cho mỗi mục."


def _require_private(mode: PrivacyMode) -> None:
    if mode is not PrivacyMode.PRIVATE:
        raise PrivateModeRequired


def _checked(name: str) -> tuple[str, str]:
    """(cleaned, normalized) or InvalidTagName."""
    cleaned = " ".join(unicodedata.normalize("NFC", name).split())
    normalized = normalized_if_valid(cleaned, max_length=TAG_NAME_MAX_LENGTH)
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
            group = TagGroup(
                name=cleaned,
                normalized=normalize_name(cleaned),
                single_choice=single_choice,
                position=position,
            )
            insert_record(group)
            return group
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
    cleaned = clean_group_name(name, mode=mode, exclude_id=group_id)
    values = (cleaned, single_choice, position)
    if (group.name, group.single_choice, group.position) == values:
        return group  # nothing to change: no write, no sync churn
    group.name, group.single_choice, group.position = values
    group.normalized = normalize_name(group.name)
    try:
        with transaction.atomic():
            save_record(group, fields=["name", "normalized", "single_choice", "position"])
    except IntegrityError:
        raise DuplicateTagName from None
    return group


@transaction.atomic
def delete_group(group_id: UUID, *, mode: PrivacyMode) -> None:
    _require_private(mode)
    if Tag.objects.filter(group_id=group_id).exists():
        raise GroupNotEmpty
    group = TagGroup.objects.filter(pk=group_id).first()
    if group is not None:
        delete_record(group)


def create_tag(group_id: UUID, *, mode: PrivacyMode, name: str) -> Tag:
    _require_private(mode)
    if not TagGroup.objects.filter(pk=group_id).exists():
        raise GroupNotFound
    cleaned = clean_tag_name(group_id, name, mode=mode)
    try:
        with transaction.atomic():
            tag = Tag(group_id=group_id, name=cleaned, normalized=normalize_name(cleaned))
            insert_record(tag)
            return tag
    except IntegrityError:
        raise DuplicateTagName from None


@transaction.atomic
def rename_tag(tag_id: UUID, *, mode: PrivacyMode, name: str) -> Tag:
    _require_private(mode)
    tag = get_tag(tag_id, mode=mode)
    cleaned = clean_tag_name(tag.group_id, name, mode=mode, exclude_id=tag_id)
    if tag.name == cleaned:
        return tag  # nothing to change: no write, no sync churn
    tag.name = cleaned
    tag.normalized = normalize_name(tag.name)
    try:
        with transaction.atomic():
            save_record(tag, fields=["name", "normalized"])
    except IntegrityError:
        raise DuplicateTagName from None
    # The tag's text is in the search document of every entry that has it. No stamp:
    # those entries did not change, so sync sees no write for them.
    indexing.reindex_tag(tag.pk)
    return tag


@transaction.atomic
def delete_tag(tag_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    """Delete a tag; every entry that had it is untagged and stamped (sync)."""
    _require_private(mode)
    entry_ids = list(EntryTag.objects.filter(tag_id=tag_id).values_list("entry_id", flat=True))
    tag = Tag.objects.filter(pk=tag_id).first()
    if tag is not None:
        delete_record(tag)  # its links go with it, on both machines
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
    ensure_still_visible(entry.pk, mode=mode)
    return link


@transaction.atomic
def untag_entry(entry_id: UUID, tag_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    entry = get_entry(entry_id, mode=mode)
    deleted, _ = EntryTag.objects.filter(entry=entry, tag_id=tag_id).delete()
    if deleted:
        save_with_stamp(entry, now=now, fields=[])
        ensure_still_visible(entry.pk, mode=mode)


def check_tag_choice(tag_ids: Sequence[UUID], *, mode: PrivacyMode) -> set[UUID]:
    """Resolve the chosen ids and enforce each single-choice group."""
    wanted = dict.fromkeys(tag_ids)
    tags = [get_tag(tag_id, mode=mode) for tag_id in wanted]
    single_choice_groups: set[UUID] = set()
    for tag in tags:
        if tag.group.single_choice:
            if tag.group_id in single_choice_groups:
                raise OneTagPerGroup
            single_choice_groups.add(tag.group_id)
    return set(wanted)


@transaction.atomic
def set_entry_tags(
    entry_id: UUID, tag_ids: Sequence[UUID], *, mode: PrivacyMode, now: datetime
) -> None:
    """Replace the visible portion of an entry's tags in one sync revision."""
    entry = get_entry(entry_id, mode=mode)
    wanted = check_tag_choice(tag_ids, mode=mode)
    current = {tag.pk for tag in list_entry_tags(entry_id, mode=mode)}
    if wanted == current:
        return
    removed = current - wanted
    if removed:
        EntryTag.objects.filter(entry=entry, tag_id__in=removed).delete()
    EntryTag.objects.bulk_create(
        EntryTag(entry=entry, tag_id=tag_id) for tag_id in sorted(wanted - current)
    )
    save_with_stamp(entry, now=now, fields=[])
    ensure_still_visible(entry.pk, mode=mode)
