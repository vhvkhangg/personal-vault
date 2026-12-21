"""Media's own private flag for sync's immediate-hide rules."""

from __future__ import annotations

from uuid import UUID

from apps.media.models import Media


def is_private(row: Media) -> bool:
    return row.is_private


def mark_row_private(row: Media) -> None:
    row.is_private = True
    row.is_primary = False


def hide_here(media_id: UUID) -> bool:
    # Private on, main image off, in one update, rev unchanged.
    return (
        Media._base_manager.filter(pk=media_id)
        .exclude(is_private=True, is_primary=False)
        .update(is_private=True, is_primary=False)
        > 0
    )
