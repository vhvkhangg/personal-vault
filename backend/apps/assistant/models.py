"""The machine-local chunk index, rebuilt from Reader scans and Ollama."""

from django.db import models

from shared.ids import new_id
from shared.privacy import Sensitivity


class Chunk(models.Model):
    id = models.UUIDField("ID", primary_key=True, default=new_id, editable=False)
    number = models.PositiveBigIntegerField("Số hiệu", unique=True)
    page_id = models.UUIDField("ID trang", db_index=True)
    source = models.CharField("Nguồn", max_length=40)
    order = models.PositiveIntegerField("Thứ tự")
    heading = models.PositiveIntegerField("Heading", null=True, blank=True)
    title = models.TextField("Tiêu đề")
    path = models.TextField("Đường heading", blank=True)
    body = models.TextField("Nội dung", blank=True)
    sha256 = models.CharField("Mã SHA-256", max_length=64)
    sensitivity = models.CharField(
        "Mức riêng tư",
        max_length=7,
        choices=[(Sensitivity.PUBLIC, "Công khai"), (Sensitivity.PRIVATE, "Riêng tư")],
    )
    vector = models.BinaryField("Vector", null=True)
    vector_model = models.CharField("Model vector", max_length=100, blank=True)

    class Meta:
        verbose_name = "đoạn"
        verbose_name_plural = "đoạn"
        constraints = [
            models.UniqueConstraint(
                fields=("page_id", "order"),
                name="assistant_chunk_page_order",
                violation_error_message="Trang đã có đoạn ở vị trí này.",
            )
        ]
        indexes = [models.Index(fields=("source",), name="assistant_chunk_source")]

    def __str__(self) -> str:
        return str(self.pk)
