from datetime import date
from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.film.models import EPISODE_NUMBER_MAX, Film, FilmFormat, FilmStyle
from apps.vault.models import ProgressStatus, ReleaseStatus
from apps.vault.schemas import EntryOut, NameIn


class FilmIn(Schema):
    names: list[NameIn] = Field(max_length=20)
    format: FilmFormat
    style: FilmStyle
    cast_text: str = ""
    nsfw: bool = False
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str = ""
    creators_text: str = ""
    review: str = ""


class FilmPatch(Schema):
    """Only the keys sent are changed; sensitivity has its own vault service."""

    format: FilmFormat | None = None
    style: FilmStyle | None = None
    cast_text: str | None = None
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str | None = None
    creators_text: str | None = None
    review: str | None = None


class FilmOut(EntryOut):
    format: str
    style: str
    cast_text: str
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
    creators_text: str
    review: str

    @staticmethod
    def resolve_country(film: Film) -> UUID | None:
        return film.country_id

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
