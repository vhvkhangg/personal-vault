"""Entry and item writes. Link writes stamp their own revisions and leave both ends alone."""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.collection import selectors
from apps.collection.models import (
    DESCRIPTION_MAX,
    DUPLICATE_ITEM_MESSAGE,
    ITEM_NOTE_MAX,
    Collection,
    CollectionItem,
)
from apps.collection.rules import InvalidRule, Rule
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode
from shared.text import clean_multiline

RANK_MAX = 32_767


class InvalidCollection(vault_reads.VaultError):
    public_message = "Mô tả dài quá 2 000 ký tự."


class InvalidCollectionChange(vault_reads.VaultError):
    public_message = "Bộ sưu tập chỉ đổi được mô tả và điều kiện."


class FillingIsFixed(vault_reads.VaultError):
    """From by hand to by conditions, or back."""

    public_message = "Cách xếp mục chọn lúc tạo nên không đổi được."


class FillsItself(vault_reads.VaultError):
    public_message = "Bộ này tự đầy theo điều kiện. Sửa điều kiện thay vì thêm mục."


class InvalidItemNote(vault_reads.VaultError):
    public_message = "Ghi chú của mục dài quá 1 000 ký tự."


class InvalidItemPosition(vault_reads.VaultError):
    public_message = "Thứ tự từ 1 đến 32 767."


class InvalidCollectionItem(vault_reads.VaultError):
    public_message = "Mục chỉ đổi được ghi chú và thứ tự."


class NestedCollection(vault_reads.VaultError):
    public_message = "Bộ sưu tập không chứa bộ sưu tập khác."


class DuplicateCollectionItem(vault_reads.VaultError):
    public_message = DUPLICATE_ITEM_MESSAGE


class NormalEntriesOnly(vault_reads.VaultError):
    public_message = "Bộ sưu tập thường chỉ chứa mục thường."


class NsfwEntriesOnly(vault_reads.VaultError):
    public_message = "Bộ sưu tập NSFW chỉ chứa mục NSFW."


class CollectionNotEmpty(vault_reads.VaultError):
    public_message = "Lấy hết các mục ra trước khi đổi dấu NSFW của bộ sưu tập."


class ItemsChanged(vault_reads.VaultError):
    public_message = "Các mục vừa thay đổi ở nơi khác. Hãy tải lại trang rồi sửa lại."


def clean_description(text: object) -> str:
    if not isinstance(text, str):
        raise InvalidCollection
    cleaned = clean_multiline(text)
    if len(cleaned) > DESCRIPTION_MAX:
        raise InvalidCollection
    return cleaned


def clean_rule(rule: object, *, mode: PrivacyMode) -> Rule:
    """The conditions as typed: a key left out asks nothing. A tag this mode does not see is
    refused like a missing one."""
    if not isinstance(rule, Mapping):
        raise InvalidRule
    cleaned = Rule.from_json({**Rule().to_json(), **rule})
    seen = vault_reads.tag_rows(mode=mode).filter(pk__in=cleaned.every_tag).count()
    if seen < len(cleaned.every_tag):
        raise InvalidRule
    return cleaned


def clean_item_note(text: object) -> str:
    if not isinstance(text, str):
        raise InvalidItemNote
    cleaned = clean_multiline(text)
    if len(cleaned) > ITEM_NOTE_MAX:
        raise InvalidItemNote
    return cleaned


def check_rank(value: object) -> int:
    if type(value) is not int or not 1 <= value <= RANK_MAX:
        raise InvalidItemPosition
    return value


def check_item_entry(entry: Entry, *, nsfw: bool) -> None:
    """Can a collection with this mark hold the entry?"""
    if entry.kind == Collection.entry_kind():
        raise NestedCollection
    if entry.nsfw != nsfw:
        raise NsfwEntriesOnly if nsfw else NormalEntriesOnly


def check_new_mark(collection_id: UUID) -> None:
    """The mark of a collection changes only while its page shows no item. One in the trash
    counts its items too: a choice in a conflict may mark it and bring it back."""
    if selectors.has_items(collection_id, mode=PrivacyMode.PRIVATE):
        raise CollectionNotEmpty


def take_out_before_mark(entry: Entry, nsfw: bool) -> str:
    """The vault's mark hook: no collection keeps an item of the other kind. An entry
    leaves the collections that will not match it; a collection that shows no item drops
    the rows its page leaves out (a trashed entry, a mixed row)."""
    if entry.kind == Collection.entry_kind():
        check_new_mark(entry.pk)
        leaving = CollectionItem.objects.filter(collection_id=entry.pk)
    else:
        leaving = CollectionItem.objects.filter(entry_id=entry.pk).exclude(collection__nsfw=nsfw)
    items = list(leaving)
    for item in items:
        vault.delete_record(item)
    if not items or entry.kind == Collection.entry_kind():
        return ""
    return f"Đã lấy mục này khỏi {len(items)} bộ sưu tập."


@transaction.atomic
def create_collection(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    description: str = "",
    nsfw: bool = False,
    rule: object = None,
) -> Collection:
    """Filled by hand, or with a `rule` (`clean_rule`) by itself: that never changes later."""
    vault.check_nsfw(Collection.entry_kind(), mode=mode, nsfw=nsfw)  # before a tag is looked up
    entry_id = vault.create_named_entry(
        Collection,
        mode=mode,
        now=now,
        names=names,
        nsfw=nsfw,
        description=clean_description(description),
        rule=None if rule is None else clean_rule(rule, mode=mode).to_json(),
    )
    return selectors.get_collection(entry_id, mode=mode)


@transaction.atomic
def update_collection(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Collection:
    row = selectors.get_collection(entry_id, mode=mode)
    if changes.keys() - {"description", "rule"}:
        raise InvalidCollectionChange
    cleaned: dict[str, object] = {}
    if "description" in changes:
        cleaned["description"] = clean_description(changes["description"])
    if "rule" in changes:
        rule = changes["rule"]
        if (rule is None) != (row.rule is None):
            raise FillingIsFixed
        if rule is not None:
            cleaned["rule"] = clean_rule(rule, mode=mode).to_json()
    changed = [field for field, value in cleaned.items() if getattr(row, field) != value]
    for field in changed:
        setattr(row, field, cleaned[field])
    if changed:
        vault.save_with_stamp(row, now=now, fields=changed)
    return row


def _write_order(order: Sequence[CollectionItem]) -> None:
    """Number the shown items from 1. A leftover mixed row is never written: it shows
    nowhere, so its stored number moves nothing."""
    for position, item in enumerate(order, start=1):
        if item.position != position:
            item.position = position
            vault.save_record(item, fields=["position"])


def _move(item: CollectionItem, rank: int, siblings: Sequence[CollectionItem]) -> None:
    order = [row for row in siblings if row.pk != item.pk]
    order.insert(rank - 1, item)
    _write_order(order)


@transaction.atomic
def add_item(
    collection_id: UUID,
    *,
    mode: PrivacyMode,
    entry_id: UUID,
    note: str = "",
    position: int | None = None,
) -> CollectionItem:
    collection = selectors.get_collection(collection_id, mode=mode)
    if collection.rule is not None:
        raise FillsItself
    entry = vault_reads.get_entry(entry_id, mode=mode)
    check_item_entry(entry, nsfw=collection.nsfw)
    cleaned = clean_item_note(note)
    siblings = list(selectors.items_in_order(collection_id, mode=mode))
    last = len(siblings) + 1
    rank = last if position is None else check_rank(position)
    item = CollectionItem(
        collection=collection,
        entry=entry,
        note=cleaned,
        position=selectors.next_position(collection_id, mode=mode),
    )
    try:
        with transaction.atomic():  # Keep the transaction usable on a duplicate insert.
            vault.insert_record(item)
    except IntegrityError:
        if (
            any(row.entry_id == entry_id for row in siblings)
            or selectors.items_in_order(
                collection_id,
                mode=mode,
            )
            .filter(entry_id=entry_id)
            .exists()
        ):
            raise DuplicateCollectionItem from None
        raise
    if rank < last:
        _move(item, rank, siblings)
    return item


@transaction.atomic
def update_item(
    item_id: UUID, *, mode: PrivacyMode, changes: Mapping[str, object]
) -> CollectionItem:
    item = selectors.get_item(item_id, mode=mode)
    if changes.keys() - {"note", "position"}:
        raise InvalidCollectionItem
    note = clean_item_note(changes["note"]) if "note" in changes else item.note
    siblings: list[CollectionItem] = []
    move_to = None
    if "position" in changes:
        rank = check_rank(changes["position"])
        siblings = list(selectors.items_in_order(item.collection_id, mode=mode))
        current = next(index for index, row in enumerate(siblings, start=1) if row.pk == item_id)
        effective_rank = min(rank, len(siblings))
        if effective_rank != current:
            move_to = effective_rank
    if note != item.note:
        item.note = note
        vault.save_record(item, fields=["note"])
    if move_to is not None:
        _move(item, move_to, siblings)
    return item


@transaction.atomic
def remove_item(item_id: UUID, *, mode: PrivacyMode) -> None:
    vault.delete_record(selectors.get_item(item_id, mode=mode))


@transaction.atomic
def reorder_items(collection_id: UUID, *, mode: PrivacyMode, item_ids: Sequence[UUID]) -> None:
    if selectors.get_collection(collection_id, mode=mode).rule is not None:
        raise FillsItself
    items = {item.pk: item for item in selectors.items_in_order(collection_id, mode=mode)}
    if len(item_ids) != len(items) or set(item_ids) != items.keys():
        raise ItemsChanged
    _write_order([items[item_id] for item_id in item_ids])


@dataclass(frozen=True)
class TypedRow:
    key: Hashable
    typed: int | None
    old_rank: int | None


def order_by_typed_numbers(rows: Sequence[TypedRow]) -> list[Hashable]:
    def sort_key(index_and_row: tuple[int, TypedRow]) -> tuple[bool, int, bool, bool, int, int]:
        index, row = index_and_row
        new_number = row.old_rank is None or row.typed != row.old_rank
        return (
            row.typed is None,
            row.typed or 0,
            not new_number,
            row.old_rank is None,
            row.old_rank or 0,
            index,
        )

    return [row.key for _, row in sorted(enumerate(rows), key=sort_key)]
