from django.db import models

from apps.vault.models import NAME_MAX_LENGTH, Entry
from shared.ids import new_id

NOTE_BODY_MAX = 200_000


class Note(Entry):
    # The default reverse name "note" clashes with note text fields on other entries.
    entry_ptr = models.OneToOneField(
        Entry,
        on_delete=models.CASCADE,
        parent_link=True,
        primary_key=True,
        related_name="+",
        editable=False,
    )
    body = models.TextField("nội dung", blank=True)

    class Meta:
        verbose_name = "ghi chú"
        verbose_name_plural = "ghi chú"


class NoteLink(models.Model):
    """A `[[…]]` in the text of a note. Worked out from it on each machine (`links.py`), never
    synced: which note it leads to depends on the titles of now, so it keeps only the words."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    note = models.ForeignKey(
        Note, on_delete=models.CASCADE, related_name="links", verbose_name="ghi chú"
    )
    target = models.CharField("đích", max_length=NAME_MAX_LENGTH, db_index=True)  # normalised
    order = models.PositiveIntegerField("thứ tự")

    class Meta:
        verbose_name = "liên kết của ghi chú"
        verbose_name_plural = "liên kết của ghi chú"
        constraints = [
            models.UniqueConstraint(
                fields=["note", "order"],
                name="knowledge_notelink_order",
                violation_error_message="Đã có liên kết ở vị trí này trong ghi chú.",
            )
        ]

    def __str__(self) -> str:
        return str(self.pk)
