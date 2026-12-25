from datetime import datetime
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field, model_validator

from apps.vault.models import (
    NAME_MAX_LENGTH,
    RATING_MAX,
    RATING_MIN,
    Entry,
    NameLanguage,
    RunStatus,
)
from apps.vault.selectors import MODULE_SEARCH_MAX, PRIMARY_NAME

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
