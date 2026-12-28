"""Shared rules for pieces of a work (docs/modules/work-parts.md → Rules).

Pattern: Template Method — `clean_part` checks title, note, summary and mark/note pairing
once for both chapters and episodes; module-specific messages ("chương" / "tập") are passed
by the caller.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from contextlib import AbstractContextManager
from uuid import UUID

from apps.vault import indexing
from apps.vault.models import (
    PART_NOTE_NEEDS_MARK_MESSAGE,
    PART_TITLE_MAX_LENGTH,
    PART_TITLE_MESSAGE,
    EntryPiece,
    WorkPart,
)
from apps.vault.selectors import VaultError
from shared.text import clean_multiline

PART_FIELDS = frozenset({"title", "marked", "note", "summary"})


class InvalidPartValue(VaultError, ValueError):
    """A part field has the wrong type or an unknown key."""

    public_message = "Thông tin của mục này không hợp lệ."


class PartTitleTooLong(InvalidPartValue):
    public_message = PART_TITLE_MESSAGE


class MarkOffWithNote(InvalidPartValue):
    public_message = PART_NOTE_NEEDS_MARK_MESSAGE


def _clean_title(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidPartValue
    return " ".join(unicodedata.normalize("NFC", value).split())


def _clean_multiline(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidPartValue
    return clean_multiline(value)


def clean_part(
    changes: Mapping[str, object],
    *,
    current: WorkPart | None = None,
    mark_off_error: type[VaultError] = MarkOffWithNote,
) -> dict[str, object]:
    """Validate and normalise `WorkPart` fields in `changes` against `current` (None on create).

    Writing a non-empty note sets `marked=True` when `marked` is not explicitly given;
    turning `marked` off while a note remains raises `mark_off_error`.
    """
    if set(changes) - PART_FIELDS:
        raise InvalidPartValue
    cleaned: dict[str, object] = {}
    if "title" in changes:
        title = _clean_title(changes["title"])
        if len(title) > PART_TITLE_MAX_LENGTH:
            raise PartTitleTooLong
        cleaned["title"] = title
    if "note" in changes:
        cleaned["note"] = _clean_multiline(changes["note"])
    if "summary" in changes:
        cleaned["summary"] = _clean_multiline(changes["summary"])
    if "marked" in changes:
        marked = changes["marked"]
        if type(marked) is not bool:
            raise InvalidPartValue
        cleaned["marked"] = marked

    current_marked = False if current is None else current.marked
    current_note = "" if current is None else current.note
    final_note = str(cleaned["note"]) if "note" in cleaned else current_note

    if "marked" in cleaned:
        if final_note and not cleaned["marked"]:
            raise mark_off_error
    elif final_note and not current_marked:
        cleaned["marked"] = True
    return cleaned


def index_piece(piece: EntryPiece) -> None:
    """Rebuild the search document and assistant chunks of the entry this piece belongs to."""
    indexing.index_piece(piece)


def defer_index(entry_id: UUID) -> AbstractContextManager[None]:
    """Defer index rebuilds for `entry_id` until exiting the block cleanly, then rebuild once."""
    return indexing.defer_index(entry_id)
