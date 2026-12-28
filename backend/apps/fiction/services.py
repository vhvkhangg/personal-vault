"""Writes for stories and chapters (docs/modules/fiction.md, docs/modules/work-parts.md).

Story writes check fiction's own fields and delegate shared fields to `vault.create_work` /
`update_work` (Template Method). Chapters are synced records of their own (`insert_record`,
`save_record`, `delete_record`): editing one never stamps its story, and every write
rebuilds the story's search document and assistant chunks via `vault.index_piece`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.fiction import selectors
from apps.fiction.models import (
    AT_LAST_CHAPTER_MESSAGE,
    CHAPTER_COUNT_MESSAGE,
    CHAPTER_NOTE_NEEDS_MARK_MESSAGE,
    CHAPTER_NUMBER_MESSAGE,
    CHAPTERS_MAX,
    COUNT_MANAGED_BY_VOLUMES_MESSAGE,
    DUPLICATE_CHAPTER_MESSAGE,
    PROGRESS_MESSAGE,
    VOLUME_CHAPTERS_MESSAGE,
    VOLUME_MESSAGE,
    Chapter,
    ChapterKind,
    Fiction,
    FictionFormat,
)
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode
from shared.work_place import VOLUME_MAX, Place, PlaceKind, clean_place_number

FICTION_INPUT_FIELDS = frozenset({"format", "chapter_count", "volume_chapters", "progress"})
FICTION_MODEL_FIELDS = frozenset(
    {
        "format",
        "chapter_count",
        "volume_chapters",
        "progress_volume",
        "progress_kind",
        "progress_number",
    }
)
CHAPTER_FIELDS = frozenset({"volume", "kind", "number", *vault.PART_FIELDS})
_DIGITS_RE = re.compile(r"^[0-9]{1,5}\Z")


class InvalidFictionValue(VaultError, ValueError):
    """A story field is out of range or has an invalid value."""

    public_message = "Định dạng truyện không có trong danh sách."


class InvalidChapterCount(InvalidFictionValue):
    public_message = CHAPTER_COUNT_MESSAGE


class InvalidVolumeChapters(InvalidFictionValue):
    public_message = VOLUME_CHAPTERS_MESSAGE


class ChapterCountManagedByVolumes(InvalidFictionValue):
    public_message = COUNT_MANAGED_BY_VOLUMES_MESSAGE


class InvalidProgress(InvalidFictionValue):
    public_message = PROGRESS_MESSAGE


class AtLastChapter(VaultError):
    public_message = AT_LAST_CHAPTER_MESSAGE


class InvalidChapter(VaultError, ValueError):
    public_message = "Thông tin chương không hợp lệ."


class InvalidVolume(InvalidChapter):
    public_message = VOLUME_MESSAGE


class InvalidChapterNumber(InvalidChapter):
    public_message = CHAPTER_NUMBER_MESSAGE


class DuplicateChapter(VaultError):
    public_message = DUPLICATE_CHAPTER_MESSAGE


class ChapterNoteNeedsMark(vault.MarkOffWithNote):
    public_message = CHAPTER_NOTE_NEEDS_MARK_MESSAGE


def parse_volume_chapters(raw: object) -> tuple[int, ...]:
    """Parse '12, 10, 15' or a sequence of ints into validated per-volume chapter counts."""
    values: list[int] = []
    if isinstance(raw, str):
        text = unicodedata.normalize("NFC", raw).strip()
        if not text:
            return ()
        for part in text.split(","):
            piece = part.strip()
            if not _DIGITS_RE.match(piece):
                raise InvalidVolumeChapters
            values.append(int(piece))
    elif isinstance(raw, Sequence) and not isinstance(raw, bytes | bytearray):
        for item in raw:
            if type(item) is not int:
                raise InvalidVolumeChapters
            values.append(item)
    else:
        raise InvalidVolumeChapters

    if len(values) > VOLUME_MAX:
        raise InvalidVolumeChapters
    if any(not 0 <= count <= CHAPTERS_MAX for count in values):
        raise InvalidVolumeChapters
    if sum(values) > CHAPTERS_MAX:
        raise InvalidVolumeChapters
    return tuple(values)


def format_volume_chapters(volumes: Sequence[int]) -> str:
    return ", ".join(str(count) for count in volumes)


def _clean_volume(value: object) -> int:
    if value is None:
        return 0
    if type(value) is not int or not 1 <= value <= VOLUME_MAX:
        raise InvalidVolume
    return value


def _clean_kind(value: object) -> str:
    if not isinstance(value, str) or value not in ChapterKind.values:
        raise InvalidChapter
    return str(value)


def _clean_number(value: object) -> Decimal:
    if not isinstance(value, Decimal):
        raise InvalidChapterNumber
    try:
        return clean_place_number(value)
    except ValueError:
        raise InvalidChapterNumber from None


def make_place(*, volume: object, kind: object, number: object) -> Place:
    """Build a `Place` from raw progress fields, raising `InvalidProgress` on any bad value."""
    try:
        vol = _clean_volume(volume)
        knd = PlaceKind(_clean_kind(kind))
        num = _clean_number(number)
        return Place(vol, knd, num)
    except VaultError, ValueError:
        raise InvalidProgress from None


def check_volumes_and_count(
    values: Mapping[str, object],
    *,
    current_volumes: str = "",
    creating: bool = False,
) -> dict[str, object]:
    """Validate `volume_chapters` and `chapter_count` together (services and admin)."""
    has_vol = "volume_chapters" in values
    has_count = "chapter_count" in values
    cleaned: dict[str, object] = {}

    count: int | None = None
    if has_count:
        raw_count = values["chapter_count"]
        if raw_count is not None and (
            type(raw_count) is not int or not 0 <= raw_count <= CHAPTERS_MAX
        ):
            raise InvalidChapterCount
        count = raw_count

    if has_vol:
        parsed = parse_volume_chapters(values["volume_chapters"])
        cleaned["volume_chapters"] = format_volume_chapters(parsed)
        if parsed:
            total = sum(parsed)
            if has_count and (not creating or count is not None) and count != total:
                raise ChapterCountManagedByVolumes
            cleaned["chapter_count"] = total
        elif has_count:
            cleaned["chapter_count"] = count
        return cleaned

    if has_count:
        if current_volumes:
            existing_total = sum(parse_volume_chapters(current_volumes))
            if count != existing_total:
                raise ChapterCountManagedByVolumes
        cleaned["chapter_count"] = count
    return cleaned


def _cleaned_own(
    values: Mapping[str, object], *, current: Fiction | None = None
) -> dict[str, object]:
    cleaned: dict[str, object] = {}
    if "format" in values:
        if values["format"] not in FictionFormat.values:
            raise InvalidFictionValue
        cleaned["format"] = values["format"]
    cleaned.update(
        check_volumes_and_count(
            values,
            current_volumes="" if current is None else current.volume_chapters,
            creating=current is None,
        )
    )
    if "progress" in values:
        progress = values["progress"]
        if progress is None:
            cleaned["progress_volume"] = 0
            cleaned["progress_kind"] = ""
            cleaned["progress_number"] = None
        elif isinstance(progress, Place):
            cleaned["progress_volume"] = progress.group
            cleaned["progress_kind"] = str(progress.kind)
            cleaned["progress_number"] = progress.number
        else:
            raise InvalidProgress
    return cleaned


def create_fiction(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    format: FictionFormat,
    chapter_count: int | None = None,
    volume_chapters: str | Sequence[int] = "",
    progress: Place | None = None,
    work: vault.WorkData = vault.WorkData(),  # noqa: B008 - frozen, never mutated
    nsfw: bool = False,
) -> Fiction:
    own = _cleaned_own(
        {
            "format": format,
            "chapter_count": chapter_count,
            "volume_chapters": volume_chapters,
            "progress": progress,
        }
    )
    return vault.create_work(
        Fiction,
        mode=mode,
        now=now,
        names=names,
        work=work,
        nsfw=nsfw,
        **own,
    )


@transaction.atomic
def update_fiction(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Fiction:
    story = selectors.get_fiction(entry_id, mode=mode)
    # Raw progress columns are internal storage; callers must pass `progress` as Place | None.
    if set(changes) & {"progress_volume", "progress_kind", "progress_number"}:
        raise vault.InvalidWorkValue
    own = _cleaned_own(
        {k: v for k, v in changes.items() if k in FICTION_INPUT_FIELDS},
        current=story,
    )
    forwarded = {k: v for k, v in changes.items() if k not in FICTION_INPUT_FIELDS}
    forwarded.update(own)
    return vault.update_work(
        Fiction,
        entry_id,
        mode=mode,
        now=now,
        changes=forwarded,
        own_fields=FICTION_MODEL_FIELDS,
    )


@transaction.atomic
def next_chapter(entry_id: UUID, *, mode: PrivacyMode, now: datetime) -> Fiction:
    """Move a story's progress to the next place in its chapter list."""
    story = selectors.get_fiction(entry_id, mode=mode)
    choices = selectors.chapter_choices(story.pk, mode=mode)
    target = selectors.next_place(
        choices,
        story.progress_place,
        chapter_count=story.chapter_count,
        volumes=story.volume_list,
    )
    if target is None:
        raise AtLastChapter
    return update_fiction(story.pk, mode=mode, now=now, changes={"progress": target})


@contextmanager
def _unique_chapter() -> Iterator[None]:
    try:
        with transaction.atomic():
            yield
    except IntegrityError:
        raise DuplicateChapter from None


def check_chapter_unique(
    story_id: UUID,
    *,
    mode: PrivacyMode,
    volume: int,
    kind: str,
    number: Decimal,
    exclude: UUID | None = None,
) -> None:
    """Refuse a duplicate (story, volume, kind, number) before saving (used by admin forms)."""
    existing = selectors.list_chapters(story_id, mode=mode).filter(
        volume=volume, kind=kind, number=number
    )
    if exclude is not None:
        existing = existing.exclude(pk=exclude)
    if existing.exists():
        raise DuplicateChapter


@transaction.atomic
def add_chapter(
    story_id: UUID,
    *,
    mode: PrivacyMode,
    volume: int | None = None,
    kind: ChapterKind | PlaceKind | str = ChapterKind.CHAPTER,
    number: Decimal,
    title: str = "",
    marked: bool | None = None,
    note: str = "",
    summary: str = "",
) -> Chapter:
    """Record a chapter for a visible live story without stamping the story."""
    story = selectors.get_fiction(story_id, mode=mode)
    vol = _clean_volume(volume)
    knd = _clean_kind(kind)
    num = _clean_number(number)
    part_changes: dict[str, object] = {"title": title, "note": note, "summary": summary}
    if marked is not None:
        part_changes["marked"] = marked
    part = vault.clean_part(part_changes, current=None, mark_off_error=ChapterNoteNeedsMark)
    chapter = Chapter(
        story=story,
        volume=vol,
        kind=knd,
        number=num,
        title=str(part["title"]),
        marked=bool(part.get("marked", False)),
        note=str(part["note"]),
        summary=str(part["summary"]),
    )
    with _unique_chapter():
        vault.insert_record(chapter)
    vault.index_piece(chapter)
    return chapter


@transaction.atomic
def update_chapter(
    chapter_id: UUID, *, mode: PrivacyMode, changes: Mapping[str, object]
) -> Chapter:
    """Edit any field of a recorded chapter without stamping the story."""
    chapter = selectors.get_chapter(chapter_id, mode=mode)
    if set(changes) - CHAPTER_FIELDS:
        raise InvalidChapter
    values: dict[str, Any] = {}
    if "volume" in changes:
        values["volume"] = _clean_volume(changes["volume"])
    if "kind" in changes:
        values["kind"] = _clean_kind(changes["kind"])
    if "number" in changes:
        values["number"] = _clean_number(changes["number"])
    part_changes = {k: v for k, v in changes.items() if k in vault.PART_FIELDS}
    if part_changes:
        values.update(
            vault.clean_part(part_changes, current=chapter, mark_off_error=ChapterNoteNeedsMark)
        )
    changed = [key for key, value in values.items() if getattr(chapter, key) != value]
    if not changed:
        return chapter
    for key in changed:
        setattr(chapter, key, values[key])
    with _unique_chapter():
        vault.save_record(chapter, fields=changed)
    vault.index_piece(chapter)
    return chapter


@transaction.atomic
def remove_chapter(chapter_id: UUID, *, mode: PrivacyMode) -> None:
    """Delete a recorded chapter for good without stamping the story."""
    chapter = selectors.get_chapter(chapter_id, mode=mode)
    vault.delete_record(chapter)
    vault.index_piece(chapter)
