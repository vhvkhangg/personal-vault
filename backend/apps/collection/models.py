from typing import TYPE_CHECKING

from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id

DESCRIPTION_MAX = 2_000
ITEM_NOTE_MAX = 1_000
DUPLICATE_ITEM_MESSAGE = "Mục này đã có trong bộ sưu tập."


class Collection(Entry):
    if TYPE_CHECKING:
        # Annotated by the collection selectors: the items put in by hand. For any collection
        # ask `selectors.count_items`.
        item_count: int

    entry_ptr = models.OneToOneField(
        Entry,
        on_delete=models.CASCADE,
        parent_link=True,
        primary_key=True,
        related_name="+",
        editable=False,
    )
    description = models.TextField("mô tả", blank=True)
    # Null: filled by hand. Else the collection fills itself, and has no `CollectionItem`; the
    # form is that of `rules.Rule`. Never both, and never changed from one to the other.
    rule = models.JSONField("điều kiện", null=True, blank=True, default=None, editable=False)

    class Meta:
        verbose_name = "bộ sưu tập"
        verbose_name_plural = "bộ sưu tập"


class CollectionItem(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    collection = models.ForeignKey(
        Collection,
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="bộ sưu tập",
    )
    entry = models.ForeignKey(
        Entry,
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="mục",
    )
    note = models.TextField("ghi chú", blank=True)
    # Stored order may exceed the rank limit after many appends. Only ranks among
    # visible items are shown, accepted as input or compared with an input rank.
    position = models.PositiveBigIntegerField("thứ tự")
    rev = models.UUIDField("phiên bản", default=new_id, editable=False)

    class Meta:
        ordering = ("position", "id")
        verbose_name = "mục trong bộ sưu tập"
        verbose_name_plural = "mục trong bộ sưu tập"
        constraints = [
            models.UniqueConstraint(
                fields=("collection", "entry"),
                name="collection_item_once",
                violation_error_message=DUPLICATE_ITEM_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)
