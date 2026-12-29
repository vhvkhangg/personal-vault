from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id

CAPTION_MAX_LENGTH = 300
CAPTION_HELP = f"Ví dụ: Bàn cạnh cửa sổ. Tối đa {CAPTION_MAX_LENGTH} ký tự."
DUPLICATE_PICTURE_MESSAGE = "Ảnh này đã có trong mục."
ONE_PRIMARY_MESSAGE = "Mục này đã có ảnh chính."
TRASHED_PRIMARY_MESSAGE = "Ảnh trong Thùng rác không thể là ảnh chính."
PRIMARY_HELP = "Mỗi mục có một ảnh chính, ví dụ poster hoặc ảnh đại diện."


class ContentType(models.TextChoices):
    JPEG = "image/jpeg", "JPG"
    PNG = "image/png", "PNG"
    WEBP = "image/webp", "WebP"
    GIF = "image/gif", "GIF"


class Media(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="+", verbose_name="mục")
    is_primary = models.BooleanField("ảnh chính", default=False, help_text=PRIMARY_HELP)
    caption = models.CharField(
        "chú thích", max_length=CAPTION_MAX_LENGTH, default="", blank=True, help_text=CAPTION_HELP
    )
    content_type = models.CharField("định dạng", max_length=10, choices=ContentType, editable=False)
    size = models.PositiveIntegerField("dung lượng", editable=False)
    width = models.PositiveIntegerField("chiều rộng", editable=False)
    height = models.PositiveIntegerField("chiều cao", editable=False)
    sha256 = models.CharField("mã SHA-256", max_length=64, editable=False)
    created_at = models.DateTimeField("ngày thêm", editable=False)
    deleted_at = models.DateTimeField(
        "lúc bỏ vào thùng rác", null=True, blank=True, db_index=True, editable=False
    )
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
                condition=models.Q(deleted_at__isnull=True) | models.Q(is_primary=False),
                name="media_trashed_not_primary",
                violation_error_message=TRASHED_PRIMARY_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)
