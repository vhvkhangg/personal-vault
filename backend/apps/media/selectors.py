"""Live attachments, with the entry and the image's own visibility both enforced."""

from uuid import UUID

from django.db.models import OuterRef, QuerySet, Subquery

from apps.media.errors import DuplicatePicture, MediaNotFound, PrivateDuplicatePicture
from apps.media.models import Media
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode


def media_rows(*, mode: PrivacyMode) -> QuerySet[Media]:
    rows = vault.visible_links(Media.objects.all(), mode=mode, ends=("entry",))
    if mode is not PrivacyMode.PRIVATE:
        rows = rows.filter(is_private=False)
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


def duplicate_error(
    entry_id: UUID, digest: str, *, mode: PrivacyMode
) -> type[DuplicatePicture] | None:
    """An exact upload match on a visible entry can disclose only the fixed error."""
    matches = Media.objects.filter(entry_id=entry_id, sha256=digest)
    rows = vault.visible_links(matches, mode=mode, ends=("entry",))
    private = rows.values_list("is_private", flat=True).first()
    if private is None:
        return None
    if private and mode is not PrivacyMode.PRIVATE:
        return PrivateDuplicatePicture
    return DuplicatePicture


def admin_rows(*, mode: PrivacyMode) -> QuerySet[Media]:
    entries = vault.entry_rows(Entry.objects.filter(pk=OuterRef("entry_id")), mode=mode)
    return (
        media_rows(mode=mode)
        .select_related("entry")
        .annotate(**{vault.PRIMARY_NAME: Subquery(entries.values(vault.PRIMARY_NAME)[:1])})
    )
