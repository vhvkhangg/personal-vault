from typing import TYPE_CHECKING

from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id

DESCRIPTION_MAX = 2_000
ITEM_NOTE_MAX = 1_000
DUPLICATE_ITEM_MESSAGE = "Mục này đã có trong bộ sưu tập."


class Collection(Entry):
    if TYPE_CHECKING:
        item_count: int  # annotated by the collection selectors

    entry_ptr = models.OneToOneField(
        Entry,
        on_delete=models.CASCADE,
        parent_link=True,
        primary_key=True,
        related_name="+",
        editable=False,
    )
    description = models.TextField("mô tả", blank=True)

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
    # A stored position can span gaps from invisible rows or past removals. The
    # input rank limit is independent so those gaps cannot refuse a PUBLIC append.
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
