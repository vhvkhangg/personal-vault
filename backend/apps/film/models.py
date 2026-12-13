"""Films and series with their episode list (docs/modules/film.md)."""

from django.db import models

from apps.vault.models import Entry, ProgressStatus, Work
from shared.ids import new_id

EPISODE_TITLE_MAX_LENGTH = 200
EPISODE_NUMBER_MAX = 32_767  # fits a small integer column, for seasons and numbers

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


class Episode(models.Model):
    """One episode of a film: a child record that follows its film's sensitivity.

    Episode, season and watched counts are computed from these rows, never typed.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    film = models.ForeignKey(
        Film, on_delete=models.CASCADE, related_name="episodes", verbose_name="phim"
    )
    season = models.PositiveSmallIntegerField(verbose_name="mùa", help_text="Ví dụ: 1.", default=1)
    number = models.PositiveSmallIntegerField(verbose_name="số tập", help_text="Ví dụ: 3.")
    title = models.CharField(
        verbose_name="tên tập",
        help_text="Ví dụ: Tập đặc biệt; tối đa 200 ký tự.",
        max_length=EPISODE_TITLE_MAX_LENGTH,
        blank=True,
        default="",
    )
    watched = models.BooleanField(verbose_name="đã xem", default=False)
    watched_on = models.DateField(
        verbose_name="ngày xem", help_text="Để trống nếu chưa ghi ngày xem.", null=True, blank=True
    )

    class Meta:
        verbose_name = "tập"
        verbose_name_plural = "tập"
        ordering = ["season", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["film", "season", "number"],
                name="film_episode_unique_number",
                violation_error_message="Phim đã có tập này trong mùa này.",
            ),
            models.CheckConstraint(
                condition=models.Q(season__gte=1, number__gte=1),
                name="film_episode_numbers_from_one",
                violation_error_message="Mùa và số tập bắt đầu từ 1.",
            ),
            models.CheckConstraint(
                condition=models.Q(watched=True) | models.Q(watched_on__isnull=True),
                name="film_episode_date_only_if_watched",
                violation_error_message="Chỉ ghi ngày xem khi tập đã xem.",
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)  # the id only: a title of a PRIVATE film must not reach logs
