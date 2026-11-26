"""Stories (docs/modules/fiction.md)."""

from django.db import models

from apps.vault.models import Entry, ProgressStatus, Work

# How this module reads the shared `ProgressStatus` (docs/modules/vault.md → Phase 3):
# same stored values, the module's own verb.
STATUS_LABELS: dict[str, str] = {
    ProgressStatus.PLANNED: "Muốn đọc",
    ProgressStatus.IN_PROGRESS: "Đang đọc",
    ProgressStatus.DONE: "Đã đọc",
    ProgressStatus.ON_HOLD: "Tạm dừng",
    ProgressStatus.DROPPED: "Bỏ dở",
}
CHAPTERS_MAX = 2_147_483_647  # fits the database column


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
