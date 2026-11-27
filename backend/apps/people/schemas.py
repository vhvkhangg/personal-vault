from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.people.models import (
    RELATIONSHIP_DESCRIPTION_MAX_LENGTH,
    Gender,
    Person,
    PersonRole,
    RelationshipKind,
)
from apps.vault.schemas import EntryOut, NameIn


class PersonIn(Schema):
    names: list[NameIn] = Field(max_length=20)
    role: PersonRole
    nsfw: bool = False
    country: UUID | None = None
    gender: Gender | None = None
    birth_year: int | None = None
    birth_month: int | None = None
    birth_day: int | None = None
    height_cm: int | None = None
    weight_kg: int | None = None
    note: str = ""


class PersonPatch(Schema):
    """Only the keys sent are changed; sensitivity has its own vault service."""

    role: PersonRole | None = None
    country: UUID | None = None
    gender: Gender | None = None
    birth_year: int | None = None
    birth_month: int | None = None
    birth_day: int | None = None
    height_cm: int | None = None
    weight_kg: int | None = None
    note: str | None = None


class PersonOut(EntryOut):
    role: str
    country: UUID | None
    gender: str
    birth_year: int | None
    birth_month: int | None
    birth_day: int | None
    height_cm: int | None
    weight_kg: int | None
    note: str

    @staticmethod
    def resolve_country(person: Person) -> UUID | None:
        return person.country_id


class RelationshipIn(Schema):
    other: UUID
    kind: RelationshipKind
    in_contact: bool = True
    description: str = Field("", max_length=RELATIONSHIP_DESCRIPTION_MAX_LENGTH)


class RelationshipPatch(Schema):
    kind: RelationshipKind | None = None
    in_contact: bool | None = None
    description: str | None = Field(None, max_length=RELATIONSHIP_DESCRIPTION_MAX_LENGTH)


class PersonRefOut(Schema):
    id: UUID
    name: str
    role: str


class RelationshipOut(Schema):
    id: UUID
    kind: str
    in_contact: bool
    description: str
    people: list[PersonRefOut]
