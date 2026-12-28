"""Pattern: Registry / Strategy — each work app registers its AI summary adapter here.

`portability` imports neither `fiction` nor `film`; each registers a `WorkText` in its `apps.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from apps.portability.summaries.text import (
    MAX_PROMPT_PARTS,
    ParsedPart,
    PartLine,
    PromptScope,
    WorkWords,
    one_line,
)
from apps.vault.selectors import NotFoundError, VaultError
from shared.privacy import PrivacyMode

__all__ = [
    "MAX_PROMPT_PARTS",
    "InvalidPartRange",
    "ParsedPart",
    "PartLine",
    "PromptScope",
    "StoredPart",
    "StoredWork",
    "TooManyPromptParts",
    "WorkText",
    "WorkWords",
    "build_meta_line",
    "register",
]


def build_meta_line(
    other_names: tuple[str, ...] | list[str],
    credit_label: str,
    credits: tuple[str, ...] | list[str],
) -> str:
    """Format the single metadata line under `# Title` (omitted when both sides are empty)."""
    segments: list[str] = []
    cleaned_other = [text for name in other_names if (text := one_line(name))]
    if cleaned_other:
        segments.append(f"Tên khác: {', '.join(cleaned_other)}")
    cleaned_credits = [text for name in credits if (text := one_line(name))]
    if cleaned_credits:
        segments.append(f"{credit_label}: {', '.join(cleaned_credits)}")
    return " · ".join(segments)


class UnknownWorkKind(NotFoundError):
    """This entry kind does not support AI summaries."""


class InvalidPartRange(VaultError, ValueError):
    """The typed Từ / Đến bounds cannot be read or are reversed."""

    public_message = "Từ và Đến không hợp lệ; chỗ đầu không sau chỗ cuối."

    def __init__(self, message: str | None = None) -> None:
        self.public_message = message or type(self).public_message
        super().__init__(self.public_message)


class TooManyPromptParts(VaultError, ValueError):
    """A prompt range must contain between 1 and 200 parts."""

    public_message = "Chọn từ 1 đến 200 mục một lần."

    def __init__(self, message: str | None = None) -> None:
        self.public_message = message or type(self).public_message
        super().__init__(self.public_message)


@dataclass(frozen=True)
class StoredPart:
    """One stored chapter or episode row."""

    pk: UUID
    rev: UUID
    key: str
    label: str
    title: str
    summary: str


@dataclass(frozen=True)
class StoredWork:
    """Current visible state of a work for prompt building, export and preview."""

    entry_id: UUID
    kind: str
    rev: UUID
    primary_name: str
    all_names: tuple[str, ...]
    meta_line: str
    summary: str
    ideas: str
    parts: tuple[StoredPart, ...]
    default_scope: PromptScope
    default_range: tuple[str, str] | None
    has_parts: bool
    change_url_name: str
    stage_example: str
    nsfw: bool
    uses_volumes: bool


class LoadWork(Protocol):
    def __call__(self, entry_id: UUID, *, mode: PrivacyMode) -> StoredWork: ...


class PlacesBetween(Protocol):
    def __call__(
        self, entry_id: UUID, first_text: str, last_text: str, *, mode: PrivacyMode
    ) -> list[PartLine]: ...


class CheckParsedPart(Protocol):
    def __call__(self, work: StoredWork, part: ParsedPart) -> str | None: ...


class UpdateWork(Protocol):
    def __call__(
        self,
        entry_id: UUID,
        *,
        mode: PrivacyMode,
        now: datetime,
        changes: Mapping[str, object],
    ) -> object: ...


class WritePart(Protocol):
    def __call__(
        self,
        entry_id: UUID,
        *,
        mode: PrivacyMode,
        existing_id: UUID | None,
        part: ParsedPart,
    ) -> object: ...


@dataclass(frozen=True)
class WorkText:
    """Strategy registered by `fiction` or `film` for AI summary prompts, exports and imports."""

    kind: str
    words: WorkWords
    load: LoadWork
    places_between: PlacesBetween
    check_parsed_part: CheckParsedPart
    update_work: UpdateWork
    write_part: WritePart


class Registry:
    def __init__(self) -> None:
        self._works: dict[str, WorkText] = {}

    def register(self, work: WorkText) -> None:
        if self._works.get(work.kind) == work:
            return
        if work.kind in self._works:
            raise ValueError(f"a summary work adapter for {work.kind!r} is already registered")
        self._works[work.kind] = work

    def get(self, kind: str) -> WorkText:
        try:
            return self._works[kind]
        except KeyError:
            raise UnknownWorkKind from None


WORKS = Registry()
register = WORKS.register
