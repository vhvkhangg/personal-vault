"""Reads of the outbox (docs/modules/sync.md → Slice 1). A change names records by id only,
but those ids include PRIVATE ones, so only PRIVATE mode lists them (admin)."""

from __future__ import annotations

from django.db.models import QuerySet

from apps.vault.models import ENTRY_ENTITY as ENTRY_ENTITY
from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode

RECORD_LABELS = {
    ENTRY_ENTITY: "Bản ghi chính", "vault.taggroup": "Nhóm tag", "vault.tag": "Tag",
    "vault.country": "Quốc gia", "vault.language": "Ngôn ngữ", "vault.currency": "Tiền tệ",
    "people.platform": "Nền tảng", "people.relationship": "Mối quan hệ",
    "people.credit": "Người tham gia", "finance.category": "Danh mục",
    "finance.ledgerentry": "Giao dịch", "collection.collectionitem": "Mục trong bộ sưu tập",
    "media.media": "Ảnh",
}  # fmt: skip


def record_label(entity: str) -> str:
    """Display a sync entity without exposing its internal name."""
    return RECORD_LABELS.get(entity, "Bản ghi khác")


def list_changes(*, mode: PrivacyMode) -> QuerySet[SyncChange]:
    """Every change, newest first, in PRIVATE mode; none otherwise (fail-closed)."""
    if mode is not PrivacyMode.PRIVATE:
        return SyncChange.objects.none()
    return SyncChange.objects.order_by("-id")
