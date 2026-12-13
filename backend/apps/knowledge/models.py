from django.db import models

from apps.vault.models import Entry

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
