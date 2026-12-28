import math
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from ninja import Schema
from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    WithJsonSchema,
    model_validator,
)

from apps.vault import selectors
from apps.vault.models import (
    NAME_MAX_LENGTH,
    RATING_MAX,
    RATING_MIN,
    Entry,
    NameLanguage,
    RunStatus,
    WorkArc,
)
from apps.vault.selectors import MODULE_SEARCH_MAX, PRIMARY_NAME
from shared.work_place import RangeEnd, clean_place_number

MAX_TAG_FILTER = 20  # one query join per tag; more is never a real filter
MODULE_PAGE_DEFAULT = 20  # owner: fits a 4- or 5-column grid; final size with the UI


class EntryOut(Schema):
    id: UUID
    kind: str
    rating: int | None
    favorite: bool
    nsfw: bool
    name: str

    @staticmethod
    def resolve_name(entry: Entry) -> str:
        # Read from the annotation the selector added: no database query per row.
        return getattr(entry, PRIMARY_NAME, None) or ""


class TrashItemOut(EntryOut):
    deleted_at: datetime


class ErrorOut(Schema):
    detail: str


class NameIn(Schema):
    text: str = Field(max_length=NAME_MAX_LENGTH)
    language: NameLanguage


class NewNameIn(NameIn):
    primary: bool = False


class RatingIn(Schema):
    rating: int | None = Field(None, ge=RATING_MIN, le=RATING_MAX)  # null clears it


class FavoriteIn(Schema):
    favorite: bool


class NsfwIn(Schema):
    nsfw: bool


class NameOut(Schema):
    id: UUID
    text: str
    language: str
    is_primary: bool


class DedupIn(Schema):
    text: str = Field(max_length=NAME_MAX_LENGTH)
    kind: str | None = Field(None, max_length=100)  # within this kind (the default use)
    all_kinds: bool = False  # or check every kind

    @model_validator(mode="after")
    def kind_or_all_kinds(self) -> DedupIn:
        # Exactly one of the two: a kind to check within, or all_kinds=true.
        if (self.kind is not None) != self.all_kinds:
            return self
        raise ValueError("give either kind or all_kinds=true")


class NameMatchOut(Schema):
    entry_id: UUID
    kind: str
    name: str
    language: str
    in_trash: bool


class DedupOut(Schema):
    exact: list[NameMatchOut]
    similar: list[NameMatchOut]
    nsfw_exact: bool
    nsfw_similar: bool
    message: str | None


class TagOut(Schema):
    id: UUID
    name: str
    count: int


class TagGroupOut(Schema):
    id: UUID
    name: str
    single_choice: bool
    tags: list[TagOut]


class EntryTagOut(Schema):
    id: UUID
    name: str
    group_id: UUID


class SearchIn(Schema):
    text: str = Field(max_length=NAME_MAX_LENGTH)
    tags: list[UUID] = Field(default_factory=list, max_length=MAX_TAG_FILTER)  # ids, AND


class ModuleSearchIn(SearchIn):
    # An app label, e.g. "fiction"; lowercase like every kind, so matching is exact.
    module: str = Field(max_length=100, pattern=r"^[a-z][a-z0-9_]*$")
    limit: int = Field(MODULE_PAGE_DEFAULT, ge=1, le=MODULE_SEARCH_MAX)
    offset: int = Field(0, ge=0, le=MODULE_SEARCH_MAX)


class SearchGroupOut(Schema):
    module: str
    label: str
    count: int
    items: list[EntryOut]


class GlobalSearchOut(Schema):
    groups: list[SearchGroupOut]
    more: bool


class ModuleSearchOut(Schema):
    items: list[EntryOut]
    count: int
    more: bool


class ReferenceOut(Schema):
    id: UUID
    code: str
    name_vi: str
    name_en: str
    common: bool


class CountryOut(ReferenceOut):
    alpha3: str


class CurrencyOut(ReferenceOut):
    symbol: str
    minor_units: int


class RunIn(Schema):
    model_config = ConfigDict(extra="forbid")

    status: RunStatus
    started_on: str | None = ""
    ended_on: str | None = ""
    note: str | None = ""


class RunPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    status: RunStatus | None = None
    started_on: str | None = None
    ended_on: str | None = None
    note: str | None = None


class RunOut(Schema):
    id: UUID
    status: str
    started_on: str
    ended_on: str
    note: str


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


class ArcEndIn(Schema):
    model_config = ConfigDict(extra="forbid")

    group: StrictInt | None = None
    number: JsonNumber | None = None


class ArcEndOut(Schema):
    group: int | None
    number: int | float | None


class ArcIn(Schema):
    model_config = ConfigDict(extra="forbid")

    name: str
    first: ArcEndIn | None = None
    last: ArcEndIn | None = None
    summary: str = ""


class ArcPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    first: ArcEndIn | None = None
    last: ArcEndIn | None = None
    summary: str | None = None


def _arc_end_out(end: RangeEnd) -> dict[str, object]:
    return {
        "group": end.group,
        "number": None if end.number is None else _json_number(end.number),
    }


class ArcOut(Schema):
    id: UUID
    name: str
    first: ArcEndOut | None
    last: ArcEndOut | None
    range_text: str
    summary: str

    @staticmethod
    def resolve_first(arc: WorkArc) -> dict[str, object] | None:
        work_range = arc.work_range
        return None if work_range is None else _arc_end_out(work_range.first)

    @staticmethod
    def resolve_last(arc: WorkArc) -> dict[str, object] | None:
        work_range = arc.work_range
        return None if work_range is None else _arc_end_out(work_range.last)

    @staticmethod
    def resolve_range_text(arc: WorkArc) -> str:
        return selectors.arc_range_text(arc)
