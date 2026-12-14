"""Collection and link reads with the vault's visibility filters."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.apps import apps
from django.db.models import Count, IntegerField, Max, OuterRef, QuerySet, Subquery
from django.db.models.functions import Coalesce

from apps.collection.models import Collection, CollectionItem
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import vietnamese_sort_key

ITEM_ENDS = ("collection", "entry")
ITEM_COUNT = "item_count"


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
            _kind_label(entry.kind),
        )


@dataclass(frozen=True)
class ItemView:
    id: UUID
    rank: int
    note: str
    entry: EntryRef
    entry_sensitivity: Sensitivity


def _kind_label(kind: str) -> str:
    try:
        name = str(apps.get_model(kind)._meta.verbose_name)
    except LookupError, ValueError:
        return "Mục"
    return name[:1].upper() + name[1:]


def item_rows(*, mode: PrivacyMode) -> QuerySet[CollectionItem]:
    return vault.visible_links(CollectionItem.objects.all(), mode=mode, ends=ITEM_ENDS)


def items_in_order(collection_id: UUID, *, mode: PrivacyMode) -> QuerySet[CollectionItem]:
    return item_rows(mode=mode).filter(collection_id=collection_id)


def list_collections(
    *, mode: PrivacyMode, tag_ids: Sequence[UUID] = (), favorite: bool | None = None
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
    return vault.entry_rows(rows, mode=mode, tag_ids=tag_ids).annotate(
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


def list_items(collection_id: UUID, *, mode: PrivacyMode) -> list[ItemView]:
    get_collection(collection_id, mode=mode)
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
        shown.append(
            ItemView(
                row.pk,
                len(shown) + 1,
                row.note,
                EntryRef.from_entry(entry),
                vault.annotated_sensitivity(entry),
            )
        )
    return shown


def view_item(item_id: UUID, *, mode: PrivacyMode) -> ItemView:
    item = get_item(item_id, mode=mode)
    for view in list_items(item.collection_id, mode=mode):
        if view.id == item_id:
            return view
    raise CollectionItemNotFound


def addable_entry_rows(*, mode: PrivacyMode) -> QuerySet[Entry]:
    return vault.entry_rows(Entry.objects.exclude(kind=Collection.entry_kind()), mode=mode)


def addable_entries(*, mode: PrivacyMode) -> list[Entry]:
    return sorted(
        addable_entry_rows(mode=mode).order_by("pk"),
        key=lambda entry: vietnamese_sort_key(getattr(entry, vault.PRIMARY_NAME, None) or ""),
    )
