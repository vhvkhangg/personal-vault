"""Collection and link reads with the vault's visibility filters."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db.models import Count, F, IntegerField, Max, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce

from apps.collection.models import Collection, CollectionItem
from apps.collection.rules import (
    RULE_UNREADABLE,
    TAG_NOT_SEEN,
    RuleOrder,
    named_records,
    readable,
    rule_in_words,
)
from apps.vault import selectors as vault
from apps.vault.models import Entry, Tag
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

ITEM_ENDS = ("collection", "entry")
ITEM_COUNT = "item_count"
RULE_TAG_NOT_SEEN = (
    "Không thấy một tag của điều kiện nên bộ này đang trống. "
    "Mở NSFW để xem có lại không, hoặc sửa điều kiện."
)


class CollectionItemNotFound(vault.NotFoundError):
    """There is no live item whose two ends are visible in this mode."""


@dataclass(frozen=True)
class EntryRef:
    id: UUID
    name: str
    kind: str
    kind_label: str

    @classmethod
    def from_entry(cls, entry: Entry) -> EntryRef:
        return cls(
            entry.pk,
            getattr(entry, vault.PRIMARY_NAME, None) or "",
            entry.kind,
            vault.kind_label(entry.kind),
        )


@dataclass(frozen=True)
class ItemView:
    # The UUID of the item. None in a collection that fills itself: there is no item to change.
    # `Any`, or every reader of a hand-made one would have to rule out None.
    id: Any
    rank: int
    note: str
    entry: EntryRef


@dataclass(frozen=True)
class HeldIn:
    """A collection that holds the entry asked about."""

    id: UUID
    name: str
    filled: bool  # it fills itself by conditions


def item_rows(*, mode: PrivacyMode) -> QuerySet[CollectionItem]:
    """Items whose two ends are visible and have the same mark. Two machines can leave a
    mixed row (one marks an entry while the other adds it); it shows in neither mode."""
    rows = vault.visible_links(CollectionItem.objects.all(), mode=mode, ends=ITEM_ENDS)
    return rows.filter(collection__nsfw=F("entry__nsfw"))


def items_in_order(collection_id: UUID, *, mode: PrivacyMode) -> QuerySet[CollectionItem]:
    return item_rows(mode=mode).filter(collection_id=collection_id)


def has_items(collection_id: UUID, *, mode: PrivacyMode) -> bool:
    """Whether its page shows an item, or would once the collection is out of the trash."""
    items = CollectionItem.objects.filter(collection_id=collection_id)
    rows = vault.visible_links(items, mode=mode, ends=("entry",))
    return rows.filter(collection__nsfw=F("entry__nsfw")).exists()


def list_collections(
    *,
    mode: PrivacyMode,
    tag_ids: Sequence[UUID] = (),
    favorite: bool | None = None,
    only_nsfw: bool = False,
) -> QuerySet[Collection]:
    rows = Collection.objects.order_by("-updated_at", "-created_at", "-id")
    if favorite is not None:
        rows = rows.filter(favorite=favorite)
    count = (
        item_rows(mode=mode)
        .filter(collection_id=OuterRef("pk"))
        .order_by()
        .values("collection")
        .annotate(total=Count("pk"))
        .values("total")
    )
    return vault.entry_rows(rows, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw).annotate(
        **{ITEM_COUNT: Coalesce(Subquery(count, output_field=IntegerField()), 0)}
    )


def get_collection(entry_id: UUID, *, mode: PrivacyMode) -> Collection:
    row = list_collections(mode=mode).filter(pk=entry_id).first()
    if row is None:
        raise vault.EntryNotFound
    return row


def get_item(item_id: UUID, *, mode: PrivacyMode) -> CollectionItem:
    item = item_rows(mode=mode).filter(pk=item_id).first()
    if item is None:
        raise CollectionItemNotFound
    return item


def next_position(collection_id: UUID, *, mode: PrivacyMode) -> int:
    last: int | None = items_in_order(collection_id, mode=mode).aggregate(last=Max("position"))[
        "last"
    ]
    return 1 if last is None else last + 1


def members(collection: Collection, *, mode: PrivacyMode) -> QuerySet[Entry]:
    """The entries that meet the conditions of a self-filling collection now, of its own mark
    in both modes; none when its rule cannot be read or this mode does not see a tag of it."""
    rule = readable(collection.rule)
    if rule is None:
        return Entry.objects.none()
    return vault.entries_that_fit(
        mode=mode,
        kinds=rule.kinds,
        exclude_kinds=(Collection.entry_kind(),),
        tag_ids=rule.tags,
        without_tag_ids=rule.without_tags,
        rating_from=rule.rating_from,
        favorite=rule.favorite,
        statuses=rule.statuses,
    ).filter(nsfw=collection.nsfw)


def count_items(collection: Collection, *, mode: PrivacyMode) -> int:
    """How many items its page shows. One query for a self-filling one, so a list asks only for
    the rows of the page it shows."""
    if collection.rule is None:
        return collection.item_count
    return members(collection, mode=mode).count()


def rule_problem(collection: Collection, *, mode: PrivacyMode) -> str | None:
    """Why a self-filling collection is empty whatever its entries are, or None."""
    if collection.rule is None:
        return None
    rule = readable(collection.rule)
    if rule is None:
        return RULE_UNREADABLE
    seen = vault.tag_rows(mode=mode).filter(pk__in=rule.every_tag).count()
    return None if seen == len(rule.every_tag) else RULE_TAG_NOT_SEEN


def rule_tags(rule: object, *, mode: PrivacyMode) -> QuerySet[Tag]:
    """The tags a stored rule names, but for those this mode does not see."""
    asked = named_records(rule).get(vault.TAG_ENTITY, ())
    return vault.tag_rows(mode=mode).filter(pk__in=asked).order_by("pk")


def rule_text(rule: object, *, mode: PrivacyMode) -> str:
    """A stored rule in words, "" for none; of a tag this mode does not see, only that there is
    one."""
    names = dict(rule_tags(rule, mode=mode).values_list("pk", "name"))
    return rule_in_words(rule, name_of=lambda _kind, pk: names.get(pk, TAG_NOT_SEEN))


def _member_views(collection: Collection, *, mode: PrivacyMode) -> list[ItemView]:
    rows = sorted(
        members(collection, mode=mode),
        key=lambda entry: (
            vietnamese_sort_key(getattr(entry, vault.PRIMARY_NAME, None) or ""),
            entry.pk,
        ),
    )
    # A second sort keeps the order by name where it finds a tie.
    rule = readable(collection.rule)
    if rule is not None and rule.order is RuleOrder.RATING:
        rows.sort(key=lambda entry: entry.rating or 0, reverse=True)
    elif rule is not None and rule.order is RuleOrder.NEWEST:
        rows.sort(key=lambda entry: entry.created_at, reverse=True)
    return [
        ItemView(None, rank, "", EntryRef.from_entry(entry))
        for rank, entry in enumerate(rows, start=1)
    ]


def list_items(collection_id: UUID, *, mode: PrivacyMode) -> list[ItemView]:
    collection = get_collection(collection_id, mode=mode)
    if collection.rule is not None:
        return _member_views(collection, mode=mode)
    rows = list(items_in_order(collection_id, mode=mode))
    entries = vault.entry_rows(
        Entry.objects.filter(pk__in=[row.entry_id for row in rows]), mode=mode
    )
    by_id = {entry.pk: entry for entry in entries}
    shown: list[ItemView] = []
    for row in rows:
        # An item entry hidden since the links were read drops out before numbering.
        entry = by_id.get(row.entry_id)
        if entry is None:
            continue
        shown.append(ItemView(row.pk, len(shown) + 1, row.note, EntryRef.from_entry(entry)))
    return shown


def view_item(item_id: UUID, *, mode: PrivacyMode) -> ItemView:
    item = get_item(item_id, mode=mode)
    for view in list_items(item.collection_id, mode=mode):
        if view.id == item_id:
            return view
    raise CollectionItemNotFound


def collections_holding(entry_id: UUID, *, mode: PrivacyMode) -> list[HeldIn]:
    """The collections whose page shows this entry, by name; a hidden or trashed entry is
    not found."""
    vault.get_entry(entry_id, mode=mode)
    holding = item_rows(mode=mode).filter(entry_id=entry_id).order_by().values("collection_id")
    maybe = Collection.objects.filter(Q(pk__in=holding) | Q(rule__isnull=False))
    held = [
        HeldIn(row.pk, getattr(row, vault.PRIMARY_NAME, None) or "", filled=row.rule is not None)
        for row in vault.entry_rows(maybe, mode=mode)
        if row.rule is None or members(row, mode=mode).filter(pk=entry_id).exists()
    ]
    return sorted(held, key=lambda one: (vietnamese_sort_key(one.name), one.id))


def addable_entries(*, mode: PrivacyMode, nsfw: bool | None) -> list[Entry]:
    """What a collection with this mark can hold; None offers both, for one not saved yet."""
    entries = vault.picker_entries(mode=mode, exclude_kinds=(Collection.entry_kind(),))
    return [entry for entry in entries if nsfw is None or entry.nsfw == nsfw]
