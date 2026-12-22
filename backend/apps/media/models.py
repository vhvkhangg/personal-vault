from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id

DUPLICATE_PICTURE_MESSAGE = "Ảnh này đã có trong mục."
ONE_PRIMARY_MESSAGE = "Mục này đã có ảnh chính."
PRIVATE_NOT_PRIMARY_MESSAGE = "Ảnh riêng tư không làm ảnh chính được."
PRIMARY_HELP = (
    "Mỗi mục có một ảnh chính, ví dụ poster hoặc ảnh đại diện. "
    "Ảnh riêng tư không làm ảnh chính được."
)
PRIVATE_HELP = "Ẩn ảnh này ở chế độ công khai, kể cả khi mục là công khai."


class ContentType(models.TextChoices):
    JPEG = "image/jpeg", "JPG"
    PNG = "image/png", "PNG"
    WEBP = "image/webp", "WebP"
    GIF = "image/gif", "GIF"


class Media(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="+", verbose_name="mục")
    is_primary = models.BooleanField("ảnh chính", default=False, help_text=PRIMARY_HELP)
    is_private = models.BooleanField("riêng tư", default=False, help_text=PRIVATE_HELP)
    key = models.UUIDField("khóa", editable=False)
    content_type = models.CharField("định dạng", max_length=10, choices=ContentType, editable=False)
    size = models.PositiveIntegerField("dung lượng", editable=False)
    width = models.PositiveIntegerField("chiều rộng", editable=False)
    height = models.PositiveIntegerField("chiều cao", editable=False)
    sha256 = models.CharField("mã SHA-256", max_length=64, editable=False)
    created_at = models.DateTimeField("ngày thêm", editable=False)
    rev = models.UUIDField("phiên bản", default=new_id, editable=False)

    class Meta:
        ordering = ("-is_primary", "created_at", "id")
        verbose_name = "ảnh"
        verbose_name_plural = "ảnh"
        constraints = [
            models.UniqueConstraint(
                fields=("entry", "sha256"),
                name="media_once_per_entry",
                violation_error_message=DUPLICATE_PICTURE_MESSAGE,
            ),
            models.UniqueConstraint(
                fields=("entry",),
                condition=models.Q(is_primary=True),
                name="media_one_primary",
                violation_error_message=ONE_PRIMARY_MESSAGE,
            ),
            models.CheckConstraint(
                condition=~models.Q(is_primary=True, is_private=True),
                name="media_primary_not_private",
                violation_error_message=PRIVATE_NOT_PRIMARY_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class MediaKey(models.Model):
    """This machine's own copy of a key file, sealed as it is there, so each backup holds it.
    Not synced: no `rev`, no outbox row."""

    key = models.UUIDField("khóa", primary_key=True, editable=False)
    sealed = models.BinaryField("nội dung đã khóa")
    kept_at = models.DateTimeField("ngày giữ", editable=False)

    class Meta:
        verbose_name = "khóa ảnh"
        verbose_name_plural = "khóa ảnh"

    def __str__(self) -> str:
        return str(self.pk)
