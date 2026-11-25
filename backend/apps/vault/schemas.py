from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.vault.models import NAME_MAX_LENGTH, Entry
from apps.vault.selectors import PRIMARY_NAME
from apps.vault.sensitivity import annotated_sensitivity
from shared.privacy import Sensitivity


class EntryOut(Schema):
    id: UUID
    kind: str
    rating: int | None
    favorite: bool
    sensitivity: Sensitivity
    name: str

    @staticmethod
    def resolve_sensitivity(entry: Entry) -> Sensitivity:
        # Read from the annotation the selector added: no database query per row.
        return annotated_sensitivity(entry)

    @staticmethod
    def resolve_name(entry: Entry) -> str:
        return getattr(entry, PRIMARY_NAME, None) or ""


class ErrorOut(Schema):
    detail: str


class NameOut(Schema):
    id: UUID
    text: str
    language: str
    is_primary: bool


class DedupIn(Schema):
    text: str = Field(max_length=NAME_MAX_LENGTH)
    kind: str | None = None  # None: check every kind


class NameMatchOut(Schema):
    entry_id: UUID
    kind: str
    name: str
    language: str


class DedupOut(Schema):
    exact: list[NameMatchOut]
    similar: list[NameMatchOut]
    private_exact: bool
    private_similar: bool
    message: str | None
