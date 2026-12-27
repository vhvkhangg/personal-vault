"""Stories (docs/modules/fiction.md)."""

from typing import ClassVar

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
PROGRESS_MAX_LENGTH = 50


class FictionFormat(models.TextChoices):
    # Where a story comes from (manga, manhua, light novel…) is its country and
    # language, not its format (owner, 2026-11-26).
    TEXT = "text", "Truyện chữ"
    COMIC = "comic", "Truyện tranh"
    OTHER = "other", "Khác"


class Fiction(Entry, Work):
    keeps_runs: ClassVar[bool] = True

    format = models.CharField(
        verbose_name="định dạng", max_length=10, choices=FictionFormat.choices
    )
    chapter_count = models.PositiveIntegerField(
        verbose_name="số chương",
        help_text="Ví dụ: 120. Để trống nếu chưa biết.",
        null=True,
        blank=True,
    )
    progress = models.CharField(
        verbose_name="tiến độ",
        help_text="Ghi tự do, ví dụ: 15.5 hoặc Extra 2; tối đa 50 ký tự.",
        max_length=PROGRESS_MAX_LENGTH,
        blank=True,
        default="",
    )

    class Meta(Work.Meta):
        verbose_name = "truyện"
        verbose_name_plural = "truyện"
