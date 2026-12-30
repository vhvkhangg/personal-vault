from datetime import datetime
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field

from apps.feed.models import MARK_MAX, NEVER_FETCHED, FetchOutcome, Item, Source
from apps.feed.selectors import current_fetch_state
from apps.feed.services import fetch_message, public_image_url
from apps.vault.schemas import MAX_TAG_FILTER, EntryOut, NameIn
from shared.api_date import ApiDateTime


class EntryFilters(Schema):
    tags: list[UUID] = Field(default_factory=list, max_length=MAX_TAG_FILTER)
    favorite: bool | None = None


class _EntryIn(Schema):
    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    url: str


class SourceIn(_EntryIn):
    pass


class SourcePatch(Schema):
    model_config = ConfigDict(extra="forbid")

    url: str = ""


class SourceOut(EntryOut):
    url: str
    checked_at: datetime | None
    outcome: FetchOutcome | None
    message: str
    item_count: int

    @staticmethod
    def resolve_checked_at(source: Source) -> datetime | None:
        state = current_fetch_state(source)
        return None if state is None else state.checked_at

    @staticmethod
    def resolve_outcome(source: Source) -> str | None:
        state = current_fetch_state(source)
        return None if state is None else state.outcome

    @staticmethod
    def resolve_message(source: Source) -> str:
        state = current_fetch_state(source)
        if state is None:
            return NEVER_FETCHED
        return fetch_message(
            state.outcome, status_code=state.status_code, new_count=state.new_count
        )


class ArticleIn(_EntryIn):
    summary: str = ""
    published_at: ApiDateTime | None = None


class ArticlePatch(Schema):
    model_config = ConfigDict(extra="forbid")

    url: str = ""
    summary: str = ""
    published_at: ApiDateTime | None = None


class ArticleOut(EntryOut):
    url: str
    site: str
    summary: str
    published_at: datetime | None


class FetchIn(Schema):
    source_ids: list[UUID] = Field(default_factory=list)


class FetchResultOut(Schema):
    source_id: UUID
    outcome: FetchOutcome
    message: str
    new_count: int


class FetchOut(Schema):
    summary: str
    results: list[FetchResultOut]


class ItemOut(Schema):
    id: UUID
    source_id: UUID
    title: str
    summary: str
    url: str
    image_url: str
    published_at: datetime | None
    saved: bool
    read: bool

    @staticmethod
    def resolve_image_url(item: Item) -> str:
        return public_image_url(item.image_url)

    @staticmethod
    def resolve_read(item: Item) -> bool:
        return item.read_at is not None


class MarkIn(Schema):
    model_config = ConfigDict(extra="forbid")

    item_ids: list[UUID] = Field(max_length=MARK_MAX)
    read: bool


class MarkOut(Schema):
    changed: int


class SaveIn(Schema):
    item_ids: list[UUID]


class SaveOut(Schema):
    saved: list[UUID]
    already_saved: int
    no_link: int
    no_picture: int
    message: str
