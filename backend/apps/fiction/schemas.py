from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.fiction.models import Fiction, FictionFormat
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage, ProgressStatus, ReleaseStatus
from apps.vault.schemas import EntryOut


class NameIn(Schema):
    text: str = Field(max_length=NAME_MAX_LENGTH)
    language: NameLanguage


class FictionIn(Schema):
    names: list[NameIn] = Field(max_length=20)
    format: FictionFormat
    chapter_count: int | None = Field(None, ge=0)
    nsfw: bool = False
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str = ""
    creators_text: str = ""
    review: str = ""


class FictionPatch(Schema):
    """Only the keys sent are changed; sensitivity has its own vault service."""

    format: FictionFormat | None = None
    chapter_count: int | None = Field(None, ge=0)
    country: UUID | None = None
    original_language: UUID | None = None
    year: int | None = None
    release_status: ReleaseStatus | None = None
    status: ProgressStatus | None = None
    progress: str | None = None
    creators_text: str | None = None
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
    creators_text: str
    review: str

    @staticmethod
    def resolve_country(story: Fiction) -> UUID | None:
        return story.country_id

    @staticmethod
    def resolve_original_language(story: Fiction) -> UUID | None:
        return story.original_language_id
