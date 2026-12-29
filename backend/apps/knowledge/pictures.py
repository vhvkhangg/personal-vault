"""The pictures of a note and their codes in its text, `![chú thích](anh:<code>)`
(docs/modules/small-gaps.md → 2. Notes → Pictures in the text)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from uuid import UUID

from apps.knowledge import selectors
from apps.media import selectors as media
from apps.vault import selectors as vault
from shared.markdown import Picture, picture_codes
from shared.privacy import PrivacyMode

# Every character that can mean something inside the brackets; the others stay readable.
_MARKS = re.compile(r"[\\`*_\[\]<>&~=%$|^]")


def _code(picture_id: UUID) -> str:
    return picture_id.hex[-12:]


def insert_code(picture_id: UUID, caption: str) -> str:
    """What the owner pastes into the text to show the picture there, its caption as typed."""
    return f"![{_MARKS.sub(r'\\\g<0>', caption)}](anh:{_code(picture_id)})"


def pictures_by_code(note_id: UUID, *, mode: PrivacyMode) -> dict[str, Picture]:
    """The live pictures of this note only; of two with the same code the first in its box."""
    return {
        _code(picture.pk): Picture(
            small=vault.api_address("media_small", picture.pk, mode=mode),
            whole=vault.api_address("media_file", picture.pk, mode=mode),
            caption=picture.caption,
        )
        for picture in reversed(media.list_media(note_id, mode=mode))
    }


def pictures_in_text(note_of: Mapping[UUID, UUID]) -> set[UUID]:
    """Which of these pictures stand in the text of their note; `note_of`: picture → note."""
    # The check is told no mode, and unknown means PUBLIC. Notes are never NSFW.
    bodies = selectors.note_bodies(set(note_of.values()), mode=PrivacyMode.PUBLIC)
    codes = {note_id: picture_codes(body) for note_id, body in bodies.items()}
    return {
        picture_id
        for picture_id, note_id in note_of.items()
        if _code(picture_id) in codes.get(note_id, ())
    }
