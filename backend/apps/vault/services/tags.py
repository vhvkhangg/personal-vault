"""Tag groups, tags and tagging (docs/modules/vault.md → Slice 5)."""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Iterable, Sequence
from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Count, Model, QuerySet

from apps.vault import indexing
from apps.vault.models import TAG_NAME_MAX_LENGTH, EntryTag, Tag, TagGroup
from apps.vault.selectors import (
    NSFW_EXACT_MESSAGE,
    VaultError,
    get_entry,
    get_entry_or_trashed,
    get_tag,
    get_tag_group,
    list_entry_tags,
    tag_rows,
)
from apps.vault.selectors.tags import _visible_groups, _visible_tags
from apps.vault.selectors.visibility import _allowed_children
from apps.vault.services.core import normalized_if_valid, save_with_stamp
from apps.vault.services.outbox import delete_record, insert_record, save_record
from shared.privacy import PrivacyMode
from shared.text import capitalize_words, normalize_name

# Groups and tags are managed without the PIN too. A name is compared with every row, as
# the database does, but a clash with a hidden one says only the fixed text, and an id of a
# hidden tag or group is "not found" (docs/privacy.md → Special cases).


class InvalidTagName(VaultError, ValueError):
    """A group or tag name needs a letter or digit and at most 100 characters."""

    public_message = "Tên nhóm hoặc tag cần có chữ hoặc số, tối đa 100 ký tự."


class DuplicateTagName(VaultError):
    """A group with this name, or a tag with this name in the group, already exists."""

    public_message = "Đã có nhóm tên này, hoặc trong nhóm đã có tag tên này."


class HiddenTagName(DuplicateTagName):
    """The name is taken by a tag or group this mode does not show."""

    public_message = NSFW_EXACT_MESSAGE


class GroupNotEmpty(VaultError):
    """A group that still has tags cannot be deleted."""

    public_message = "Nhóm còn tag nên chưa xóa được: xóa các tag của nhóm trước."


class GroupHasMultiTagEntries(VaultError):
    """A group cannot become single-choice while an entry has several of its tags."""

    public_message = (
        "Chưa đặt được “Chỉ chọn một”: có mục đang mang nhiều tag của nhóm này. Bỏ bớt tag ở "
        "các mục đó trước."
    )


class OneTagPerGroup(VaultError):
    public_message = "Nhóm tag chỉ chọn một (như Kết thúc) chỉ nhận một tag cho mỗi mục."


def _checked(name: str) -> tuple[str, str]:
    """(cleaned, normalized) or InvalidTagName."""
    cleaned = " ".join(unicodedata.normalize("NFC", name).split())
    normalized = normalized_if_valid(cleaned, max_length=TAG_NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidTagName
    return cleaned, normalized


def _refuse_taken[M: Model](same_name: QuerySet[M], shown: QuerySet[M], own: UUID | None) -> None:
    taken = same_name if own is None else same_name.exclude(pk=own)
    if taken.filter(pk__in=shown.values("pk")).exists():
        raise DuplicateTagName
    if taken.exists():
        raise HiddenTagName


def clean_group_name(name: str, *, mode: PrivacyMode, exclude_id: UUID | None = None) -> str:
    """The group name as stored; raises if invalid or taken (admin forms use this too)."""
    cleaned, normalized = _checked(name)
    same_name = TagGroup.objects.filter(normalized=normalized)
    _refuse_taken(same_name, _visible_groups(mode=mode), exclude_id)
    return cleaned


def clean_tag_name(
    group_id: UUID, name: str, *, mode: PrivacyMode, exclude_id: UUID | None = None
) -> str:
    """The tag name as stored (word capitals); raises if invalid or taken in the group."""
    group = get_tag_group(group_id, mode=mode)
    cleaned, normalized = _checked(capitalize_words(name))
    same_name = Tag.objects.filter(group=group, normalized=normalized)
    _refuse_taken(same_name, _visible_tags(mode=mode), exclude_id)
    return cleaned


def group_has_multi_tag_entries(group_id: UUID, *, mode: PrivacyMode) -> bool:
    """Does an entry this mode may see, in the trash or not, have two or more tags of this
    group? A hidden one does not count: refusing for it would tell that it exists."""
    links = EntryTag.objects.filter(tag__group_id=group_id)
    return (
        _allowed_children(links, mode=mode, owner="entry")
        .values("entry_id")
        .annotate(n=Count("id"))
        .filter(n__gt=1)
        .exists()
    )


def check_single_choice(group: TagGroup, *, single_choice: bool, mode: PrivacyMode) -> None:
    """May the group as it is now get this mark?"""
    turning_on = single_choice and not group.single_choice
    if turning_on and group_has_multi_tag_entries(group.pk, mode=mode):
        raise GroupHasMultiTagEntries


def create_group(
    *, mode: PrivacyMode, name: str, single_choice: bool = False, position: int | None = None
) -> TagGroup:
    cleaned = clean_group_name(name, mode=mode)
    if position is None:
        position = _visible_groups(mode=mode).count()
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
        clean_group_name(name, mode=mode)  # answers with the error that fits this mode
        raise DuplicateTagName from None


@transaction.atomic
def update_group(
    group_id: UUID, *, mode: PrivacyMode, name: str, single_choice: bool, position: int
) -> TagGroup:
    group = get_tag_group(group_id, mode=mode)
    check_single_choice(group, single_choice=single_choice, mode=mode)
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
        clean_group_name(name, mode=mode, exclude_id=group_id)
        raise DuplicateTagName from None
    return group


@transaction.atomic
def delete_group(group_id: UUID, *, mode: PrivacyMode) -> None:
    group = get_tag_group(group_id, mode=mode)
    if group.tags.exists():  # a visible group with tags has a visible one
        raise GroupNotEmpty
    delete_record(group)


def create_tag(group_id: UUID, *, mode: PrivacyMode, name: str) -> Tag:
    group = get_tag_group(group_id, mode=mode)
    cleaned = clean_tag_name(group.pk, name, mode=mode)
    try:
        with transaction.atomic():
            tag = Tag(group=group, name=cleaned, normalized=normalize_name(cleaned))
            insert_record(tag)
            return tag
    except IntegrityError:
        clean_tag_name(group.pk, name, mode=mode)
        raise DuplicateTagName from None


@transaction.atomic
def rename_tag(tag_id: UUID, *, mode: PrivacyMode, name: str) -> Tag:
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
        clean_tag_name(tag.group_id, name, mode=mode, exclude_id=tag_id)
        raise DuplicateTagName from None
    # The tag's text is in the search document of every entry that has it. No stamp:
    # those entries did not change, so sync sees no write for them.
    indexing.reindex_tag(tag.pk)
    return tag


@transaction.atomic
def delete_tag(tag_id: UUID, *, mode: PrivacyMode) -> None:
    """Delete a tag; entries that had it, hidden ones too, lose the tag by cascade and
    reindex without a new rev. The answer is the same with or without a hidden one."""
    tag = get_tag(tag_id, mode=mode)
    entry_ids = list(EntryTag.objects.filter(tag=tag).values_list("entry_id", flat=True))
    delete_record(tag)  # its links go with it, on both machines
    for entry_id in entry_ids:
        indexing.index_entry(entry_id)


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


def check_tag_choice(tag_ids: Sequence[UUID], *, mode: PrivacyMode) -> set[UUID]:
    """Resolve the chosen ids and enforce each single-choice group."""
    wanted = dict.fromkeys(tag_ids)
    _one_per_single_choice_group(get_tag(tag_id, mode=mode) for tag_id in wanted)
    return set(wanted)


def _one_per_single_choice_group(tags: Iterable[Tag]) -> None:
    single_choice_groups: set[UUID] = set()
    for tag in tags:
        if tag.group.single_choice:
            if tag.group_id in single_choice_groups:
                raise OneTagPerGroup
            single_choice_groups.add(tag.group_id)


def check_new_tags(entry_id: UUID, tag_ids: Collection[UUID], *, mode: PrivacyMode) -> None:
    """The same rule for tags the owner did not type (a version mixed in a conflict): only when
    they are not those the entry has, in the trash or not. A hidden tag counts as little as an
    unknown one; a conflict that names one is itself hidden."""
    entry = get_entry_or_trashed(entry_id, mode=mode)
    current = set(EntryTag.objects.filter(entry=entry).values_list("tag_id", flat=True))
    if set(tag_ids) != current:
        tags = tag_rows(mode=mode).filter(pk__in=tag_ids)
        _one_per_single_choice_group(tags.select_related("group"))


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
