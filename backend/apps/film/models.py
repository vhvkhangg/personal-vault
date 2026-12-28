"""Films and series with their episode list (docs/modules/film.md, work-parts.md)."""

from collections.abc import Mapping
from contextlib import suppress
from typing import Any, ClassVar

from django.db import models

from apps.vault.models import PART_TITLE_MAX_LENGTH, Entry, ProgressStatus, Work, WorkPart
from shared.work_place import show_episode

EPISODE_NUMBER_MAX = 32_767  # fits a small integer column, for seasons and numbers

EPISODE_SEASON_HELP = "Ví dụ: 1."
EPISODE_NUMBER_HELP = "Ví dụ: 3."
EPISODE_TITLE_HELP = "Ví dụ: Tập đặc biệt; tối đa 200 ký tự."
EPISODE_TO_HELP = "Ví dụ: 12. Để trống nếu chỉ thêm một tập."
EPISODE_MARKED_HELP = "Tick khi tập này có đoạn đáng nhớ. Viết ghi chú thì app tự tick."
EPISODE_NOTE_HELP = "Vì sao đáng nhớ. Hiện ngay dưới Nhận xét của phim."

DUPLICATE_EPISODE_MESSAGE = "Phim đã có tập này trong mùa này."
EPISODE_NUMBERS_FROM_ONE_MESSAGE = "Mùa và số tập bắt đầu từ 1."
EPISODE_RANGE_MESSAGE = (
    "Mùa và số tập bắt đầu từ 1; tập đầu không lớn hơn tập cuối; mỗi lần thêm tối đa 500 tập."
)
NO_NEW_EPISODES_MESSAGE = "Phim đã có các tập này rồi."
EPISODE_NOTE_NEEDS_MARK_MESSAGE = "Tập này đang có ghi chú. Xóa ghi chú trước rồi bỏ tick."

# How this module reads the shared `ProgressStatus` (docs/modules/vault.md → Phase 3):
# same stored values, the module's own verb.
STATUS_LABELS: dict[str, str] = {
    ProgressStatus.PLANNED: "Muốn xem",
    ProgressStatus.IN_PROGRESS: "Đang xem",
    ProgressStatus.DONE: "Đã xem",
    ProgressStatus.ON_HOLD: "Tạm dừng",
    ProgressStatus.DROPPED: "Bỏ dở",
}


class FilmFormat(models.TextChoices):
    # Where a film comes from (anime, C-drama…) is its country and language, not its
    # format (owner, 2026-11-26).
    MOVIE = "movie", "Phim lẻ"
    SERIES = "series", "Phim bộ"
    OTHER = "other", "Khác"


class FilmStyle(models.TextChoices):
    """Hình thức: who is on screen. A film with actors from Japan is LIVE_ACTION with
    country Japan. ("Live action" in the owner's words means a film adapted from a story:
    the "Chuyển thể từ" link of Phase 4 slice 5, not this style.)"""

    LIVE_ACTION = "live_action", "Người đóng"
    ANIMATION = "animation", "Hoạt hình"
    OTHER = "other", "Khác"


class Film(Entry, Work):
    group_word: ClassVar[str] = "mùa"
    part_word: ClassVar[str] = "tập"

    format = models.CharField(verbose_name="định dạng", max_length=10, choices=FilmFormat.choices)
    style = models.CharField(verbose_name="hình thức", max_length=15, choices=FilmStyle.choices)
    # Chuyển thể từ: the story this film was made from, a link to another entry shown
    # only when the story is visible too. Always a story (checked by the services).
    adapted_from = models.ForeignKey(
        Entry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="chuyển thể từ",
    )

    class Meta(Work.Meta):
        verbose_name = "phim"
        verbose_name_plural = "phim"


class Episode(WorkPart):
    """One episode of a film: a synced record of its own, hidden when its film is.

    Episode and season counts are computed from these rows, never typed.
    """

    film = models.ForeignKey(
        Film, on_delete=models.CASCADE, related_name="episodes", verbose_name="phim"
    )
    season = models.PositiveSmallIntegerField(
        verbose_name="mùa", help_text=EPISODE_SEASON_HELP, default=1
    )
    number = models.PositiveSmallIntegerField(verbose_name="số tập", help_text=EPISODE_NUMBER_HELP)
    title = models.CharField(
        verbose_name="tên tập",
        help_text=EPISODE_TITLE_HELP,
        max_length=PART_TITLE_MAX_LENGTH,
        blank=True,
        default="",
    )
    marked = models.BooleanField(
        verbose_name="có đoạn hay",
        help_text=EPISODE_MARKED_HELP,
        default=False,
    )
    note = models.TextField(
        verbose_name="ghi chú",
        help_text=EPISODE_NOTE_HELP,
        blank=True,
        default="",
    )

    class Meta(WorkPart.Meta):
        verbose_name = "tập"
        verbose_name_plural = "tập"
        ordering = ["season", "number"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(marked=True) | models.Q(note=""),
                name="film_episode_note_needs_mark",
                violation_error_message=EPISODE_NOTE_NEEDS_MARK_MESSAGE,
            ),
            models.UniqueConstraint(
                fields=["film", "season", "number"],
                name="film_episode_unique_number",
                violation_error_message=DUPLICATE_EPISODE_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(season__gte=1, number__gte=1),
                name="film_episode_numbers_from_one",
                violation_error_message=EPISODE_NUMBERS_FROM_ONE_MESSAGE,
            ),
        ]

    @classmethod
    def place_from_row(cls, row: Mapping[str, Any]) -> str:
        with suppress(KeyError, ValueError, TypeError):
            raw_season, raw_number = row["season"], row["number"]
            if isinstance(raw_season, bool) or isinstance(raw_number, bool):
                return ""
            season, number = int(raw_season), int(raw_number)
            if 1 <= season <= EPISODE_NUMBER_MAX and 1 <= number <= EPISODE_NUMBER_MAX:
                return show_episode(season, number)
        return ""
