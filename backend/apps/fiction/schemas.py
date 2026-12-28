import math
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from ninja import Schema
from pydantic import BeforeValidator, ConfigDict, Field, StrictBool, StrictInt, WithJsonSchema

from apps.fiction.models import Chapter, Fiction, FictionFormat
from apps.vault.models import ProgressStatus, ReleaseStatus
from apps.vault.schemas import EntryOut, NameIn
from shared.work_place import PlaceKind, clean_place_number, show_place


def _parse_json_number(value: object) -> Decimal:
    if type(value) is int:
        return Decimal(value)
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("number must be finite")
        return Decimal(str(value))
    raise ValueError("expected a JSON number")


def _json_number(value: Decimal) -> int | float:
    normalized = clean_place_number(value)
    return int(normalized) if normalized == normalized.to_integral_value() else float(normalized)


type JsonNumber = Annotated[
    Decimal,
    BeforeValidator(_parse_json_number),
    WithJsonSchema({"type": "number"}),
]


class ProgressIn(Schema):
    model_config = ConfigDict(extra="forbid")

    volume: StrictInt | None = None
    kind: PlaceKind = PlaceKind.CHAPTER
    number: JsonNumber


class ProgressOut(Schema):
    volume: int | None
    kind: str
    number: int | float


class FictionIn(Schema):
    """No `nsfw` key: the path says the mark (`/api/nsfw/…` creates NSFW ones)."""

    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    format: FictionFormat
    chapter_count: StrictInt | None = None
    volume_chapters: list[StrictInt] = Field(default_factory=list)
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: ProgressIn | None = None
    review: str = ""
    summary: str = ""
    ideas: str = ""


class FictionPatch(Schema):
    """Only the keys sent are changed; the NSFW mark has its own vault service."""

    model_config = ConfigDict(extra="forbid")

    format: FictionFormat | None = None
    chapter_count: StrictInt | None = None
    volume_chapters: list[StrictInt] | None = None
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: ProgressIn | None = None
    review: str | None = None
    summary: str | None = None
    ideas: str | None = None


class FictionOut(EntryOut):
    format: str
    chapter_count: int | None
    volume_chapters: list[int]
    country: UUID | None
    original_language: UUID | None
    year: int | None
    release_status: str
    status: str
    progress: ProgressOut | None
    progress_text: str
    review: str
    summary: str
    ideas: str

    @staticmethod
    def resolve_volume_chapters(story: Fiction) -> list[int]:
        return story.volume_list

    @staticmethod
    def resolve_progress(story: Fiction) -> dict[str, object] | None:
        place = story.progress_place
        if place is None:
            return None
        return {
            "volume": None if place.group == 0 else place.group,
            "kind": str(place.kind),
            "number": _json_number(place.number),
        }

    @staticmethod
    def resolve_progress_text(story: Fiction) -> str:
        place = story.progress_place
        return "" if place is None else show_place(place)

    @staticmethod
    def resolve_country(story: Fiction) -> UUID | None:
        return story.country_id

    @staticmethod
    def resolve_original_language(story: Fiction) -> UUID | None:
        return story.original_language_id


class ChapterIn(Schema):
    model_config = ConfigDict(extra="forbid")

    volume: StrictInt | None = None
    kind: PlaceKind = PlaceKind.CHAPTER
    number: JsonNumber
    title: str = ""
    marked: StrictBool = False
    note: str = ""
    summary: str = ""


class ChapterPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    volume: StrictInt | None = None
    kind: PlaceKind | None = None
    number: JsonNumber | None = None
    title: str | None = None
    marked: StrictBool | None = None
    note: str | None = None
    summary: str | None = None


class ChapterOut(Schema):
    id: UUID
    volume: int | None
    kind: str
    number: int | float
    title: str
    marked: bool
    note: str
    summary: str

    @staticmethod
    def resolve_volume(chapter: Chapter) -> int | None:
        return None if chapter.volume == 0 else chapter.volume

    @staticmethod
    def resolve_number(chapter: Chapter) -> int | float:
        return _json_number(chapter.number)
