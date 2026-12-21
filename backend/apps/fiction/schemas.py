from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field

from apps.fiction.models import CHAPTERS_MAX, Fiction, FictionFormat
from apps.vault.models import ProgressStatus, ReleaseStatus
from apps.vault.schemas import EntryOut, NameIn
from shared.privacy import Sensitivity


class FictionIn(Schema):
    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    format: FictionFormat
    chapter_count: int | None = Field(None, ge=0, le=CHAPTERS_MAX)
    nsfw: bool = False
    sensitivity_override: Sensitivity | None = None
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str = ""
    review: str = ""


class FictionPatch(Schema):
    """Only the keys sent are changed; sensitivity has its own vault service."""

    format: FictionFormat | None = None
    chapter_count: int | None = Field(None, ge=0, le=CHAPTERS_MAX)
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str | None = None
    review: str | None = None


class FictionOut(EntryOut):
    format: str
    chapter_count: int | None
    country: UUID | None
    original_language: UUID | None
    year: int | None
    release_status: str
    status: str
    progress: str
    review: str

    @staticmethod
    def resolve_country(story: Fiction) -> UUID | None:
        return story.country_id

    @staticmethod
    def resolve_original_language(story: Fiction) -> UUID | None:
        return story.original_language_id
