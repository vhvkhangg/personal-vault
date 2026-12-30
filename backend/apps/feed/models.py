from typing import TYPE_CHECKING

from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id

URL_MAX = 2_000
KEY_MAX = 1_000
TITLE_MAX = 300
SUMMARY_MAX = 600
SITE_MAX = 255
VALIDATOR_MAX = 200
MARK_MAX = 1_000  # articles in one marking
FIRST_YEAR, LAST_YEAR = 1900, 2100  # of "ngày đăng"
FEED_URL_HELP = (
    "Địa chỉ của RSS/Atom, không phải trang chủ. Ví dụ: "
    "https://vnexpress.net/rss/tin-moi-nhat.rss. Trên trang web, tìm biểu tượng RSS "
    "hoặc link có chữ rss, feed, atom."
)
ARTICLE_URL_EXAMPLE = "https://example.com/bai-viet."
ARTICLE_URL_HELP = f"Ví dụ: {ARTICLE_URL_EXAMPLE} App tự bỏ đuôi theo dõi như ?utm_source=…"
NEVER_FETCHED = "Chưa lấy"
ITEM_COUNT = "item_count"
UNREAD_COUNT = "unread_count"
SAVED = "saved"
SOURCE_NAME = "source_name"


class Source(Entry):
    entry_ptr = models.OneToOneField(
        Entry, on_delete=models.CASCADE, parent_link=True, primary_key=True,
        related_name="+", editable=False,
    )  # fmt: skip
    url = models.CharField("địa chỉ RSS", max_length=URL_MAX, help_text=FEED_URL_HELP)

    if TYPE_CHECKING:
        item_count: int
        unread_count: int
        fetchstate: FetchState

    class Meta:
        verbose_name = "nguồn tin"
        verbose_name_plural = "nguồn tin"


class FetchOutcome(models.TextChoices):
    NEW = "new", "Có bài mới"
    NOTHING_NEW = "nothing_new", "Không có bài mới"
    REFUSED = "refused", "Trang từ chối"
    NOT_FOUND = "not_found", "Không tìm thấy RSS"
    HTTP_ERROR = "http_error", "Trang báo lỗi"
    NETWORK = "network", "Lỗi kết nối"
    TOO_LARGE = "too_large", "RSS quá lớn"
    NOT_A_FEED = "not_a_feed", "Không phải RSS/Atom"


class FetchState(models.Model):
    source = models.OneToOneField(
        Source, on_delete=models.CASCADE, primary_key=True, verbose_name="nguồn tin"
    )
    checked_at = models.DateTimeField("lấy lần cuối")
    outcome = models.CharField("kết quả", max_length=20, choices=FetchOutcome)
    status_code = models.PositiveSmallIntegerField("mã trạng thái", null=True, blank=True)
    new_count = models.PositiveIntegerField("số bài mới", default=0)
    fetched_url = models.CharField("địa chỉ RSS đã lấy", max_length=URL_MAX)
    etag = models.CharField("ETag", max_length=VALIDATOR_MAX, blank=True)
    last_modified = models.CharField("lần sửa cuối", max_length=VALIDATOR_MAX, blank=True)

    class Meta:
        verbose_name = "kết quả lấy tin"
        verbose_name_plural = "kết quả lấy tin"

    def __str__(self) -> str:
        return str(self.pk)


class Item(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    source = models.ForeignKey(
        Source, on_delete=models.CASCADE, related_name="items", verbose_name="nguồn"
    )
    key = models.CharField("khóa bài", max_length=KEY_MAX)
    url = models.CharField("link", max_length=URL_MAX, blank=True)
    title = models.CharField("tiêu đề", max_length=TITLE_MAX)
    summary = models.TextField("tóm tắt", max_length=SUMMARY_MAX, blank=True)
    image_url = models.CharField("link ảnh", max_length=URL_MAX, blank=True)
    published_at = models.DateTimeField("ngày đăng", null=True, blank=True)
    first_seen_at = models.DateTimeField("lần đầu thấy")
    last_seen_at = models.DateTimeField("lần cuối thấy")
    in_latest_feed = models.BooleanField("có trong lần lấy gần nhất", default=False)
    sort_at = models.DateTimeField("thời điểm xếp bài")
    read_at = models.DateTimeField("đọc lúc", null=True, blank=True)

    if TYPE_CHECKING:
        saved: bool
        source_name: str | None

    class Meta:
        verbose_name = "bài mới"
        verbose_name_plural = "bài mới"
        constraints = [
            models.UniqueConstraint(
                fields=["source", "key"],
                name="feed_item_source_key_unique",
                violation_error_message="Bài này đã có trong nguồn tin.",
            )
        ]
        indexes = [models.Index(fields=["sort_at"], name="feed_item_sort_at")]

    def __str__(self) -> str:
        return str(self.pk)


class Article(Entry):
    entry_ptr = models.OneToOneField(
        Entry, on_delete=models.CASCADE, parent_link=True, primary_key=True,
        related_name="+", editable=False,
    )  # fmt: skip
    url = models.CharField("link", max_length=URL_MAX, help_text=ARTICLE_URL_HELP)
    site = models.CharField("trang", max_length=SITE_MAX)
    summary = models.TextField("tóm tắt", max_length=SUMMARY_MAX, blank=True)
    published_at = models.DateTimeField("ngày đăng", null=True, blank=True)

    if TYPE_CHECKING:
        pv_tag_names: str

    class Meta:
        verbose_name = "bài đã lưu"
        verbose_name_plural = "bài đã lưu"
