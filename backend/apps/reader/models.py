"""The derived index of a vault on this machine."""

from django.db import models

from shared.ids import new_id


class LinkStatus(models.TextChoices):
    OK = "ok", "Đúng"
    AMBIGUOUS = "ambiguous", "Nhiều trang cùng tên"
    MISSING_PAGE = "missing_page", "Không có trang này"
    MISSING_HEADING = "missing_heading", "Trang có, heading không có"
    OTHER_FILE = "other_file", "Tệp không phải trang"


BROKEN_LINK_STATUSES = (LinkStatus.MISSING_PAGE, LinkStatus.MISSING_HEADING)


class Page(models.Model):
    id = models.UUIDField("ID", primary_key=True, default=new_id, editable=False)
    source = models.CharField("Nguồn", max_length=40)
    path = models.CharField("Đường dẫn", max_length=1000)
    title = models.CharField("Trang", max_length=1000)
    folder = models.CharField("Thư mục", max_length=1000, blank=True)
    position = models.PositiveIntegerField("Vị trí")
    size = models.PositiveBigIntegerField("Cỡ")
    modified_at = models.DateTimeField("Sửa lần cuối")
    sha256 = models.CharField("Mã SHA-256", max_length=64, blank=True)
    frontmatter = models.JSONField("Frontmatter", default=dict, blank=True)
    # NULL marks pages indexed before their first render.
    html = models.TextField("HTML", null=True, blank=True)  # noqa: DJ001
    problems = models.JSONField("Vấn đề", default=list, blank=True)
    scanned_at = models.DateTimeField("Quét lần cuối")

    class Meta:
        verbose_name = "trang"
        verbose_name_plural = "trang"
        constraints = [
            models.UniqueConstraint(
                fields=("source", "path"),
                name="reader_page_path",
                violation_error_message="Đường dẫn này đã có trong vault.",
            )
        ]
        indexes = [models.Index(fields=("source", "position"), name="reader_page_position")]

    def __str__(self) -> str:
        return str(self.pk)


class PageHeading(models.Model):
    id = models.UUIDField("ID", primary_key=True, default=new_id, editable=False)
    page = models.ForeignKey(Page, models.CASCADE, related_name="headings", verbose_name="Trang")
    order = models.PositiveIntegerField("Thứ tự")
    level = models.PositiveSmallIntegerField("Cấp")
    text = models.CharField("Heading", max_length=1000, blank=True)
    line = models.PositiveIntegerField("Dòng")

    class Meta:
        verbose_name = "heading"
        verbose_name_plural = "heading"
        constraints = [
            models.UniqueConstraint(
                fields=("page", "order"),
                name="reader_heading_order",
                violation_error_message="Đã có heading ở vị trí này trong trang.",
            )
        ]

    def __str__(self) -> str:
        return str(self.pk)


class PageLink(models.Model):
    id = models.UUIDField("ID", primary_key=True, default=new_id, editable=False)
    page = models.ForeignKey(
        Page, models.CASCADE, related_name="outgoing_links", verbose_name="Từ trang"
    )
    order = models.PositiveIntegerField("Thứ tự")
    line = models.PositiveIntegerField("Dòng")
    target = models.CharField("Đích", max_length=1000, blank=True)
    heading = models.CharField("Heading", max_length=1000, blank=True)
    embed = models.BooleanField("Nhúng")
    # An unreadable page keeps its links, including how their destinations are resolved.
    markdown = models.BooleanField("Liên kết Markdown")
    status = models.CharField("Trạng thái", max_length=20, choices=LinkStatus, db_index=True)
    target_page = models.ForeignKey(
        Page,
        models.SET_NULL,
        related_name="incoming_links",
        null=True,
        blank=True,
        verbose_name="Tới trang",
    )
    target_heading = models.PositiveIntegerField("Thứ tự heading đích", null=True, blank=True)

    class Meta:
        verbose_name = "liên kết"
        verbose_name_plural = "liên kết"
        constraints = [
            models.UniqueConstraint(
                fields=("page", "order"),
                name="reader_link_order",
                violation_error_message="Đã có liên kết ở vị trí này trong trang.",
            )
        ]

    def __str__(self) -> str:
        return str(self.pk)

    @property
    def label(self) -> str:
        destination = f"{self.target}#{self.heading}" if self.heading else self.target
        return f"{destination} (nhúng)" if self.embed else destination
