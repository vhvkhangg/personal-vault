"""Stories and their chapters (docs/modules/fiction.md, docs/modules/work-parts.md)."""

from collections.abc import Mapping
from contextlib import suppress
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar

from django.db import models

from apps.vault.models import (
    PART_TITLE_MAX_LENGTH,
    Entry,
    ProgressStatus,
    Work,
    WorkPart,
)
from shared.work_place import (
    PLACE_NUMBER_MAX,
    PLACE_NUMBER_MIN,
    VOLUME_MAX,
    Place,
    PlaceKind,
    show_place,
)

# How this module reads the shared `ProgressStatus` (docs/modules/vault.md → Phase 3):
# same stored values, the module's own verb.
STATUS_LABELS: dict[str, str] = {
    ProgressStatus.PLANNED: "Muốn đọc",
    ProgressStatus.IN_PROGRESS: "Đang đọc",
    ProgressStatus.DONE: "Đã đọc",
    ProgressStatus.ON_HOLD: "Tạm dừng",
    ProgressStatus.DROPPED: "Bỏ dở",
}
CHAPTERS_MAX = 20_000

CHAPTER_COUNT_HELP = "Ví dụ: 120. Để trống nếu chưa biết."
VOLUME_CHAPTERS_HELP = (
    "Chỉ điền khi mỗi quyển đếm lại từ chương 1. Ví dụ: 12, 10, 15 (quyển 1 có 12 chương). "
    "Chưa rõ quyển nào thì ghi 0."
)
PROGRESS_SELECT_HELP = "Chưa thấy chương cần chọn, ví dụ 15.5? Bấm “Thêm chương” trước."
PROGRESS_TYPED_HELP = (
    "Ví dụ: 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2. "
    "Điền Số chương thì chọn được từ danh sách."
)
VOLUME_HELP = "Để trống nếu truyện đếm chương một mạch."
CHAPTER_NUMBER_HELP = "Ví dụ: 12 hoặc 15.5."
CHAPTER_MARKED_HELP = "Tick khi chương này có đoạn đáng nhớ. Viết ghi chú thì app tự tick."
CHAPTER_NOTE_HELP = "Vì sao đáng nhớ. Hiện ngay dưới Nhận xét của truyện."

CHAPTER_COUNT_MESSAGE = "Số chương từ 0 đến 20.000."
VOLUME_CHAPTERS_MESSAGE = (
    "Số chương từng quyển ghi như 12, 10, 15; tối đa 500 quyển và 20.000 chương."
)
COUNT_MANAGED_BY_VOLUMES_MESSAGE = "Truyện đang chia quyển: sửa ở ô Số chương từng quyển."
PROGRESS_MESSAGE = "Tiến độ ghi như 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2."
AT_LAST_CHAPTER_MESSAGE = (
    "Đang ở chương cuối trong danh sách. Truyện ra thêm thì sửa số chương rồi bấm lại."
)
VOLUME_MESSAGE = "Quyển từ 1 đến 500, hoặc để trống."
CHAPTER_NUMBER_MESSAGE = "Số chương ghi như 12 hoặc 15.5, từ 0 đến 99999.99."
DUPLICATE_CHAPTER_MESSAGE = "Truyện đã có ghi chép cho chương này. Mở nó trong “Các chương” để sửa."
CHAPTER_NOTE_NEEDS_MARK_MESSAGE = "Chương này đang có ghi chú. Xóa ghi chú trước rồi bỏ tick."


class FictionFormat(models.TextChoices):
    # Where a story comes from (manga, manhua, light novel…) is its country and
    # language, not its format (owner, 2026-11-26).
    TEXT = "text", "Truyện chữ"
    COMIC = "comic", "Truyện tranh"
    OTHER = "other", "Khác"


class ChapterKind(models.TextChoices):
    CHAPTER = "chapter", "Chương"
    EXTRA = "extra", "Ngoại truyện"


class Fiction(Entry, Work):
    keeps_runs: ClassVar[bool] = True
    group_word: ClassVar[str] = "quyển"
    part_word: ClassVar[str] = "chương"

    format = models.CharField(
        verbose_name="định dạng", max_length=10, choices=FictionFormat.choices
    )
    chapter_count = models.PositiveIntegerField(
        verbose_name="số chương",
        help_text=CHAPTER_COUNT_HELP,
        null=True,
        blank=True,
    )
    volume_chapters = models.TextField(
        verbose_name="số chương từng quyển",
        help_text=VOLUME_CHAPTERS_HELP,
        blank=True,
        default="",
    )
    progress_volume = models.PositiveSmallIntegerField(verbose_name="quyển đang đọc", default=0)
    progress_kind = models.CharField(
        verbose_name="loại tiến độ",
        max_length=10,
        choices=ChapterKind.choices,
        blank=True,
        default="",
    )
    progress_number = models.DecimalField(
        verbose_name="số đang đọc",
        max_digits=7,
        decimal_places=2,
        null=True,
        blank=True,
    )

    class Meta(Work.Meta):
        verbose_name = "truyện"
        verbose_name_plural = "truyện"
        constraints = [
            *Work.Meta.constraints,
            models.CheckConstraint(
                condition=models.Q(chapter_count__isnull=True)
                | models.Q(chapter_count__gte=0, chapter_count__lte=CHAPTERS_MAX),
                name="fiction_fiction_chapter_count_range",
                violation_error_message=CHAPTER_COUNT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(volume_chapters="") | models.Q(chapter_count__isnull=False),
                name="fiction_fiction_volumes_have_count",
                violation_error_message=COUNT_MANAGED_BY_VOLUMES_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(
                    progress_volume=0, progress_kind="", progress_number__isnull=True
                )
                | models.Q(
                    progress_volume__gte=0,
                    progress_volume__lte=VOLUME_MAX,
                    progress_kind__in=ChapterKind.values,
                    progress_number__isnull=False,
                    progress_number__gte=PLACE_NUMBER_MIN,
                    progress_number__lte=PLACE_NUMBER_MAX,
                ),
                name="fiction_fiction_progress_valid",
                violation_error_message=PROGRESS_MESSAGE,
            ),
        ]

    @property
    def progress_place(self) -> Place | None:
        if not self.progress_kind or self.progress_number is None:
            return None
        return Place(self.progress_volume, PlaceKind(self.progress_kind), self.progress_number)

    @property
    def volume_list(self) -> list[int]:
        if not self.volume_chapters:
            return []
        return [int(part.strip()) for part in self.volume_chapters.split(",")]


class Chapter(WorkPart):
    """One recorded chapter or side story of a fiction entry (docs/modules/work-parts.md)."""

    story = models.ForeignKey(
        Fiction,
        on_delete=models.CASCADE,
        related_name="chapters",
        verbose_name="truyện",
    )
    volume = models.PositiveSmallIntegerField(
        verbose_name="quyển",
        help_text=VOLUME_HELP,
        default=0,
    )
    kind = models.CharField(
        verbose_name="loại",
        max_length=10,
        choices=ChapterKind.choices,
        default=ChapterKind.CHAPTER,
    )
    number = models.DecimalField(
        verbose_name="số",
        help_text=CHAPTER_NUMBER_HELP,
        max_digits=7,
        decimal_places=2,
    )
    title = models.CharField(
        verbose_name="tên chương",
        max_length=PART_TITLE_MAX_LENGTH,
        blank=True,
        default="",
    )
    marked = models.BooleanField(
        verbose_name="có đoạn hay",
        help_text=CHAPTER_MARKED_HELP,
        default=False,
    )
    note = models.TextField(
        verbose_name="ghi chú",
        help_text=CHAPTER_NOTE_HELP,
        blank=True,
        default="",
    )

    class Meta(WorkPart.Meta):
        verbose_name = "chương"
        verbose_name_plural = "chương"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(marked=True) | models.Q(note=""),
                name="fiction_chapter_note_needs_mark",
                violation_error_message=CHAPTER_NOTE_NEEDS_MARK_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(volume__gte=0, volume__lte=VOLUME_MAX),
                name="fiction_chapter_volume_range",
                violation_error_message=VOLUME_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(number__gte=PLACE_NUMBER_MIN, number__lte=PLACE_NUMBER_MAX),
                name="fiction_chapter_number_range",
                violation_error_message=CHAPTER_NUMBER_MESSAGE,
            ),
            models.UniqueConstraint(
                fields=["story", "volume", "kind", "number"],
                name="fiction_chapter_unique_place",
                violation_error_message=DUPLICATE_CHAPTER_MESSAGE,
            ),
        ]

    @property
    def place(self) -> Place:
        return Place(self.volume, PlaceKind(self.kind), self.number)

    @classmethod
    def place_from_row(cls, row: Mapping[str, Any]) -> str:
        with suppress(KeyError, ValueError, TypeError, InvalidOperation):
            return show_place(
                Place(int(row["volume"]), PlaceKind(str(row["kind"])), Decimal(str(row["number"])))
            )
        return ""
