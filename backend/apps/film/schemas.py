from datetime import date
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field

from apps.film import selectors
from apps.film.models import EPISODE_NUMBER_MAX, Film, FilmFormat, FilmStyle
from apps.vault.models import ProgressStatus, ReleaseStatus
from apps.vault.schemas import EntryOut, NameIn


class FilmIn(Schema):
    """No `nsfw` key: the path says the mark (`/api/nsfw/…` creates NSFW ones)."""

    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    format: FilmFormat
    style: FilmStyle
    adapted_from: UUID | None = None  # a story this mode sees
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str = ""
    review: str = ""


class FilmPatch(Schema):
    """Only the keys sent are changed; the NSFW mark has its own vault service."""

    format: FilmFormat | None = None
    style: FilmStyle | None = None
    adapted_from: UUID | None = None
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str | None = None
    review: str | None = None


class AdaptedFromOut(Schema):
    id: UUID
    name: str


class FilmOut(EntryOut):
    format: str
    style: str
    adapted_from: AdaptedFromOut | None  # only when the story is visible (both-ends rule)
    # Computed from the episode list by the selectors (docs/modules/film.md → Models).
    episode_count: int
    season_count: int
    watched_count: int
    country: UUID | None
    original_language: UUID | None
    year: int | None
    release_status: str
    status: str
    progress: str
    review: str

    @staticmethod
    def resolve_country(film: Film) -> UUID | None:
        return film.country_id

    @staticmethod
    def resolve_adapted_from(film: Film) -> dict[str, object] | None:
        # Read from the selector's annotations, never `adapted_from_id`.
        source = getattr(film, selectors.SOURCE, None)
        if source is None:
            return None
        return {"id": source, "name": getattr(film, selectors.SOURCE_NAME, None) or ""}

    @staticmethod
    def resolve_original_language(film: Film) -> UUID | None:
        return film.original_language_id


class EpisodeRangeIn(Schema):
    season: int = Field(1, ge=1, le=EPISODE_NUMBER_MAX)
    first: int = Field(ge=1, le=EPISODE_NUMBER_MAX)
    last: int = Field(ge=1, le=EPISODE_NUMBER_MAX)


class WatchedUpToIn(Schema):
    season: int = Field(1, ge=1, le=EPISODE_NUMBER_MAX)
    number: int = Field(ge=1, le=EPISODE_NUMBER_MAX)
    watched_on: date | None = None


class EpisodePatch(Schema):
    """Only the keys sent are changed."""

    title: str | None = None
    watched: bool | None = None
    watched_on: date | None = None


class EpisodeOut(Schema):
    id: UUID
    season: int
    number: int
    title: str
    watched: bool
    watched_on: date | None
