"""Pictures in the admin "Thùng rác" page (docs/modules/media.md → In the trash)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from apps.media import selectors, services
from apps.media.models import Media
from apps.vault import selectors as vault
from apps.vault.admin_kit import api_address
from apps.vault.trash_kinds import DeleteTexts, TrashLine, TrashSummary
from shared.privacy import PrivacyMode

MEDIA_TRASH_KEY = "media.media"
MEDIA_KIND_LABEL = "Ảnh"
NAMELESS_LABEL = "—"
DELETE_PICTURE_QUESTION = (
    "Xóa hẳn ảnh này? Ảnh mất cả trên Google Drive và hai máy, không lấy lại được."
)
ENTRY_DELETE_CLAUSE = "ảnh thì mất cả trên Google Drive và hai máy"
EMPTY_TRASH_CLAUSE = "Ảnh mất cả trên Google Drive và hai máy"


def entry_label(media: Media) -> str:
    """Display an image's owning entry as `"Tên (Loại)"`, using `"—"` when nameless."""
    name = str(getattr(media, vault.PRIMARY_NAME, None) or NAMELESS_LABEL)
    return f"{name} ({vault.kind_label(media.entry.kind)})"


def picture_label(media: Media) -> str:
    """Display an image in confirmation lists and "Thùng rác"."""
    return f"Ảnh của {entry_label(media)}"


class MediaTrashKind:
    """Trashed pictures of live entries, backed by `media.selectors` and `media.services`."""

    key = MEDIA_TRASH_KEY
    delete_texts: DeleteTexts | None = DeleteTexts(
        item_question=DELETE_PICTURE_QUESTION,
        entry_clause=ENTRY_DELETE_CLAUSE,
        empty_clause=EMPTY_TRASH_CLAUSE,
    )

    def _token(self, media: Media) -> str:
        return vault.state_token((("media.media", media.pk, media.rev, media.entry.nsfw),))

    def _line(self, media: Media, *, mode: PrivacyMode) -> TrashLine:
        if media.deleted_at is None:
            raise RuntimeError("Trashed media is missing deleted_at")
        return TrashLine(
            source=self.key,
            id=media.pk,
            name=picture_label(media),
            kind_label=MEDIA_KIND_LABEL,
            deleted_at=media.deleted_at,
            token=self._token(media),
            small_url=api_address("media_small", media.pk, mode=mode),
        )

    def present_kinds(self, *, mode: PrivacyMode) -> Sequence[tuple[str, str]]:
        return (
            ((self.key, MEDIA_KIND_LABEL),)
            if selectors.trashed_media_rows(mode=mode).exists()
            else ()
        )

    def count(self, *, mode: PrivacyMode, kind: str | None = None) -> int:
        if kind is not None and kind != self.key:
            return 0
        return selectors.trashed_media_rows(mode=mode).count()

    def list_lines(
        self, *, mode: PrivacyMode, limit: int, kind: str | None = None
    ) -> list[TrashLine]:
        if kind is not None and kind != self.key:
            return []
        rows = selectors.trashed_admin_rows(mode=mode)[:limit]
        return [self._line(row, mode=mode) for row in rows]

    def get_line(self, item_id: UUID, *, mode: PrivacyMode) -> TrashLine | None:
        row = selectors.get_trashed_admin_media(item_id, mode=mode)
        return None if row is None else self._line(row, mode=mode)

    def purge_token(self, item_id: UUID, *, mode: PrivacyMode) -> str | None:
        row = selectors.get_trashed_admin_media(item_id, mode=mode)
        return None if row is None else self._token(row)

    def summary(self, *, mode: PrivacyMode) -> TrashSummary:
        count, token = selectors.trashed_summary(mode=mode)
        return TrashSummary(count=count, token=token)

    def restore(self, item_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
        del now
        services.restore_media(item_id, mode=mode)

    def purge(self, item_id: UUID, *, mode: PrivacyMode) -> None:
        services.purge_media(item_id, mode=mode)

    def empty(self, *, mode: PrivacyMode, only_nsfw: bool = False) -> int:
        services.empty_media_trash(mode=mode, only_nsfw=only_nsfw)
        return 0
