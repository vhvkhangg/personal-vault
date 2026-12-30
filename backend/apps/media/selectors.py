"""Live attachments: a picture shows when its entry does."""

from collections.abc import Collection, Iterable
from itertools import batched
from uuid import UUID

from django.db.models import OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce

from apps.media import adapters
from apps.media.errors import MediaNotFound
from apps.media.models import Media
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode

LOW_DISK_NOTE = "Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải: dọn bớt ổ đĩa, app sẽ tự tải tiếp."


def media_rows(*, mode: PrivacyMode) -> QuerySet[Media]:
    rows = vault.visible_links(Media.objects.all(), mode=mode, ends=("entry",))
    return rows.filter(deleted_at__isnull=True).order_by("-created_at", "-id")


def trashed_media_rows(*, mode: PrivacyMode, only_nsfw: bool = False) -> QuerySet[Media]:
    """Trashed pictures of live entries this mode sees, newest deletion first."""
    rows = vault.visible_links(Media.objects.all(), mode=mode, ends=("entry",))
    if only_nsfw:
        rows = rows.filter(entry__nsfw=True)
    return rows.filter(deleted_at__isnull=False).order_by("-deleted_at", "-id")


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


def get_trashed_media(media_id: UUID, *, mode: PrivacyMode) -> Media:
    row = trashed_media_rows(mode=mode).filter(pk=media_id).first()
    if row is None:
        raise MediaNotFound
    return row


def get_small_media(media_id: UUID, *, mode: PrivacyMode) -> Media:
    """A live or trashed picture of a live entry this mode sees (for its small picture)."""
    row = (
        vault.visible_links(Media.objects.all(), mode=mode, ends=("entry",))
        .filter(pk=media_id)
        .first()
    )
    if row is None:
        raise MediaNotFound
    return row


def main_image(entry_id: UUID, *, mode: PrivacyMode) -> Media | None:
    return media_rows(mode=mode).filter(entry_id=entry_id, is_primary=True).first()


def main_images(entry_ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, Media]:
    """The main image of each of `entry_ids` that has one, in one query."""
    rows = media_rows(mode=mode).filter(entry_id__in=entry_ids, is_primary=True)
    return {row.entry_id: row for row in rows}


def every_image(*, mode: PrivacyMode) -> QuerySet[Media]:
    """Internal, for the copies kept here: every image, those of trashed entries included,
    newest first. PUBLIC mode has none."""
    rows = Media.objects.order_by("-created_at", "-id")
    return rows if mode is PrivacyMode.PRIVATE else rows.none()


def images_to_check(*, mode: PrivacyMode, only_nsfw: bool = False) -> QuerySet[Media]:
    """For "Kiểm tra ảnh": the pictures of every entry this mode sees, with its name; those in
    the trash, by themselves or with their entry, included. Newest first."""
    live = vault.entry_rows(Entry.objects.all(), mode=mode, only_nsfw=only_nsfw)
    trashed = vault.list_trash(mode=mode, only_nsfw=only_nsfw)
    seen = Q(entry__in=live.values("pk")) | Q(entry__in=trashed.order_by().values("pk"))
    own = OuterRef("entry_id")
    name = Coalesce(
        *(
            Subquery(entries.filter(pk=own).values(vault.PRIMARY_NAME)[:1])
            for entries in (live, trashed)
        )
    )
    rows = Media.objects.filter(seen).select_related("entry")
    return rows.annotate(**{vault.PRIMARY_NAME: name}).order_by("-created_at", "-id")


def existing_image_ids(ids: Iterable[UUID], *, mode: PrivacyMode) -> set[UUID]:
    """Which of `ids` have any Media row (live, trashed, or of an NSFW/trashed entry).
    Only PRIVATE answers whether a row exists; never decide a deletion on a PUBLIC answer."""
    if mode is not PrivacyMode.PRIVATE:
        return set()
    found: set[UUID] = set()
    for chunk in batched(ids, 500, strict=False):
        found.update(Media.objects.filter(pk__in=chunk).values_list("pk", flat=True))
    return found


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
    return f"{counts} {LOW_DISK_NOTE}"


def page_notes(*, mode: PrivacyMode) -> list[str]:
    """The lines on the sync page."""
    return [picture_note(mode=mode)]


def has_picture(entry_id: UUID, digest: str, *, mode: PrivacyMode) -> bool:
    """Whether this entry already has a live picture with these bytes."""
    return media_rows(mode=mode).filter(entry_id=entry_id, sha256=digest).exists()


def has_trashed_picture(entry_id: UUID, digest: str, *, mode: PrivacyMode) -> bool:
    """Whether this entry already has a picture with these bytes in the trash."""
    return trashed_media_rows(mode=mode).filter(entry_id=entry_id, sha256=digest).exists()


def _with_entry_name(rows: QuerySet[Media], *, mode: PrivacyMode) -> QuerySet[Media]:
    entries = vault.entry_rows(Entry.objects.filter(pk=OuterRef("entry_id")), mode=mode)
    return rows.select_related("entry").annotate(
        **{vault.PRIMARY_NAME: Subquery(entries.values(vault.PRIMARY_NAME)[:1])}
    )


def admin_rows(*, mode: PrivacyMode) -> QuerySet[Media]:
    return _with_entry_name(media_rows(mode=mode), mode=mode)


def trashed_admin_rows(*, mode: PrivacyMode) -> QuerySet[Media]:
    return _with_entry_name(trashed_media_rows(mode=mode), mode=mode)


def get_trashed_admin_media(media_id: UUID, *, mode: PrivacyMode) -> Media | None:
    return trashed_admin_rows(mode=mode).filter(pk=media_id).first()


def trashed_summary(*, mode: PrivacyMode) -> tuple[int, str]:
    """Count and state token of trashed pictures of live entries visible in `mode`."""
    rows = list(
        trashed_media_rows(mode=mode).order_by("id").values_list("id", "rev", "entry__nsfw")
    )
    parts = [("media.media", pk, rev, nsfw) for pk, rev, nsfw in rows]
    return len(rows), vault.state_token(parts)
