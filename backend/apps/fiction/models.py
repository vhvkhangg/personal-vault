"""Stories (docs/modules/fiction.md)."""

from django.db import models

from apps.vault.models import Entry, Work


class FictionFormat(models.TextChoices):
    # Where a story comes from (manga, manhua, light novel…) is its country and
    # language, not its format (owner, 2026-11-26).
    TEXT = "text", "Truyện chữ"
    COMIC = "comic", "Truyện tranh"
    OTHER = "other", "Khác"


class Fiction(Entry, Work):
    format = models.CharField(max_length=10, choices=FictionFormat.choices)
    chapter_count = models.PositiveIntegerField(null=True, blank=True)

    class Meta(Work.Meta):
        verbose_name = "truyện"
        verbose_name_plural = "truyện"
