from datetime import datetime
from uuid import UUID

from ninja import Schema
from pydantic import Field, model_validator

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


class TrashItemOut(EntryOut):
    deleted_at: datetime


class ErrorOut(Schema):
    detail: str


class NameOut(Schema):
    id: UUID
    text: str
    language: str
    is_primary: bool


class DedupIn(Schema):
    text: str = Field(max_length=NAME_MAX_LENGTH)
    kind: str | None = None  # check within this kind (the default use)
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
    private_exact: bool
    private_similar: bool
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
