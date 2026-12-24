"""Live attachments: a picture shows when its entry does."""

from uuid import UUID

from django.db.models import OuterRef, QuerySet, Subquery

from apps.media import adapters
from apps.media.errors import MediaNotFound
from apps.media.models import Media, MediaKey
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode


def media_rows(*, mode: PrivacyMode) -> QuerySet[Media]:
    rows = vault.visible_links(Media.objects.all(), mode=mode, ends=("entry",))
    return rows.order_by("-created_at", "-id")


def list_media(entry_id: UUID, *, mode: PrivacyMode) -> list[Media]:
    vault.get_entry(entry_id, mode=mode)
    return list(
        media_rows(mode=mode).filter(entry_id=entry_id).order_by("-is_primary", "created_at", "id")
    )


def get_media(media_id: UUID, *, mode: PrivacyMode) -> Media:
    row = media_rows(mode=mode).filter(pk=media_id).first()
    if row is None:
        raise MediaNotFound
    return row


def main_image(entry_id: UUID, *, mode: PrivacyMode) -> Media | None:
    return media_rows(mode=mode).filter(entry_id=entry_id, is_primary=True).first()


def key_is_referenced(key_id: UUID, *, mode: PrivacyMode) -> bool:
    """Internal storage check, including attachments of trashed entries."""
    return mode is PrivacyMode.PRIVATE and Media.objects.filter(key=key_id).exists()


def every_image(*, mode: PrivacyMode) -> QuerySet[Media]:
    """Internal, for the copies kept here: every image, those of trashed entries included,
    newest first. PUBLIC mode has none."""
    rows = Media.objects.order_by("-created_at", "-id")
    return rows if mode is PrivacyMode.PRIVATE else rows.none()


def picture_note(*, mode: PrivacyMode) -> str:
    """The sync page's line on the pictures kept on this machine, those of NSFW and trashed
    entries too. Without the PIN it has no number and never says that there is no picture."""
    shows_counts = mode is PrivacyMode.PRIVATE
    here = adapters.local_pictures()
    kept = here.names()
    rows = list(every_image(mode=PrivacyMode.PRIVATE))
    if not rows and shows_counts:
        return "Ảnh: chưa có ảnh nào."
    missing = sum(
        not {adapters.original_path(row), adapters.small_path(row)} <= kept for row in rows
    )
    if missing == 0:
        count = f"{len(rows)} ảnh, " if shows_counts else ""
        return f"Ảnh: {count}đã giữ đủ trên máy này."
    counts = (
        f"Ảnh: {len(rows)} ảnh, {missing} ảnh chưa có trên máy này."
        if shows_counts
        else "Ảnh: còn ảnh chưa có trên máy này."
    )
    if here.has_room():
        return f"{counts} App tự tải dần khi đang mở; cần Google Drive đang chạy và có mạng."
    return f"{counts} Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải: dọn bớt ổ đĩa, app sẽ tự tải tiếp."


def page_notes(*, mode: PrivacyMode) -> list[str]:
    """The lines on the sync page: the pictures, then their keys."""
    keys = key_note(mode=mode)
    return [picture_note(mode=mode), *([] if keys is None else [keys])]


def key_note(*, mode: PrivacyMode) -> str | None:
    """The sync page's line on images whose key is not kept here yet, so no backup holds it,
    those of NSFW and trashed entries too: without the PIN it has no number."""
    count = Media.objects.exclude(key__in=MediaKey.objects.values("pk")).count()
    if count == 0:
        return None
    shown = f"{count} ảnh" if mode is PrivacyMode.PRIVATE else "một số ảnh"
    return (
        f"Chưa sao lưu được chìa khóa của {shown}: Google Drive đang tải, máy đang bận hoặc thiếu "
        "chìa khóa đồng bộ. App tự thử lại ở lần sao lưu tới."
    )


def has_picture(entry_id: UUID, digest: str, *, mode: PrivacyMode) -> bool:
    """Whether this entry already has a picture with these bytes."""
    return media_rows(mode=mode).filter(entry_id=entry_id, sha256=digest).exists()


def admin_rows(*, mode: PrivacyMode) -> QuerySet[Media]:
    entries = vault.entry_rows(Entry.objects.filter(pk=OuterRef("entry_id")), mode=mode)
    return (
        media_rows(mode=mode)
        .select_related("entry")
        .annotate(**{vault.PRIMARY_NAME: Subquery(entries.values(vault.PRIMARY_NAME)[:1])})
    )
