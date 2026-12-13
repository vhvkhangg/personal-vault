"""Writes for stories (docs/modules/fiction.md → Use cases).

Each one checks the story's own fields, then lets `vault.create_work` / `update_work`
check the shared ones and write (Template Method, vault.md → Phase 3).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from apps.fiction.models import CHAPTERS_MAX, Fiction, FictionFormat
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode, Sensitivity

FICTION_FIELDS = frozenset({"format", "chapter_count"})


class InvalidFictionValue(VaultError, ValueError):
    """A story's format must be one of the list; its chapter count a whole number >= 0."""

    public_message = "Định dạng truyện không có trong danh sách, hoặc số chương nhỏ hơn 0."


def _checked_own(values: Mapping[str, object]) -> None:
    if "format" in values and values["format"] not in FictionFormat.values:
        raise InvalidFictionValue
    count = values.get("chapter_count")
    if count is not None and (type(count) is not int or not 0 <= count <= CHAPTERS_MAX):
        raise InvalidFictionValue


def create_fiction(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    format: FictionFormat,
    chapter_count: int | None = None,
    work: vault.WorkData = vault.WorkData(),  # noqa: B008 - frozen, never mutated
    nsfw: bool = False,
    sensitivity_override: Sensitivity | None = None,
) -> Fiction:
    _checked_own({"format": format, "chapter_count": chapter_count})
    return vault.create_work(
        Fiction,
        mode=mode,
        now=now,
        names=names,
        work=work,
        nsfw=nsfw,
        sensitivity_override=sensitivity_override,
        format=format,
        chapter_count=chapter_count,
    )


def update_fiction(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Fiction:
    _checked_own({k: v for k, v in changes.items() if k in FICTION_FIELDS})
    return vault.update_work(
        Fiction, entry_id, mode=mode, now=now, changes=changes, own_fields=FICTION_FIELDS
    )
