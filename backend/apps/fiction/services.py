"""Writes for stories (docs/modules/fiction.md → Use cases).

Each one checks the story's own fields, then lets `vault.create_work` / `update_work`
check the shared ones and write (Template Method, vault.md → Phase 3).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from apps.fiction.models import CHAPTERS_MAX, PROGRESS_MAX_LENGTH, Fiction, FictionFormat
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode

FICTION_FIELDS = frozenset({"format", "chapter_count", "progress"})


class InvalidFictionValue(VaultError, ValueError):
    """A story's format must be one of the list; chapter count >= 0; progress <= 50 chars."""

    public_message = (
        "Định dạng truyện không có trong danh sách, số chương nhỏ hơn 0, "
        "hoặc tiến độ dài quá 50 ký tự."
    )


def _cleaned_own(values: Mapping[str, object]) -> dict[str, object]:
    cleaned = dict(values)
    if "format" in values and values["format"] not in FictionFormat.values:
        raise InvalidFictionValue
    count = values.get("chapter_count")
    if count is not None and (type(count) is not int or not 0 <= count <= CHAPTERS_MAX):
        raise InvalidFictionValue
    if "progress" in values:
        progress = values["progress"]
        if not isinstance(progress, str):
            raise InvalidFictionValue
        text = unicodedata.normalize("NFC", progress).strip()
        if len(text) > PROGRESS_MAX_LENGTH:
            raise InvalidFictionValue
        cleaned["progress"] = text
    return cleaned


def create_fiction(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    format: FictionFormat,
    chapter_count: int | None = None,
    progress: str = "",
    work: vault.WorkData = vault.WorkData(),  # noqa: B008 - frozen, never mutated
    nsfw: bool = False,
) -> Fiction:
    own = _cleaned_own({"format": format, "chapter_count": chapter_count, "progress": progress})
    return vault.create_work(
        Fiction,
        mode=mode,
        now=now,
        names=names,
        work=work,
        nsfw=nsfw,
        **own,
    )


def update_fiction(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Fiction:
    own = _cleaned_own({k: v for k, v in changes.items() if k in FICTION_FIELDS})
    return vault.update_work(
        Fiction,
        entry_id,
        mode=mode,
        now=now,
        changes={**changes, **own},
        own_fields=FICTION_FIELDS,
    )
