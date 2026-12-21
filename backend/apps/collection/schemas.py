from uuid import UUID

from ninja import Schema
from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from apps.vault.schemas import MAX_TAG_FILTER, EntryOut, NameIn
from shared.privacy import Sensitivity


class CollectionFilters(Schema):
    tags: list[UUID] = Field(default_factory=list, max_length=MAX_TAG_FILTER)
    favorite: bool | None = None


class CollectionIn(Schema):
    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    description: SkipValidation[str] = ""
    nsfw: bool = False
    sensitivity_override: Sensitivity | None = None


class CollectionPatch(BaseModel):
    model_config = ConfigDict(extra="allow")

    description: SkipValidation[str] = ""


class CollectionOut(EntryOut):
    description: str
    item_count: int


class ItemIn(Schema):
    entry: UUID
    note: SkipValidation[str] = ""
    # The service checks the raw value, before a boolean or string can become an int.
    position: SkipValidation[int | None] = None


class ItemPatch(BaseModel):
    model_config = ConfigDict(extra="allow")

    note: SkipValidation[str] = ""
    position: SkipValidation[int] = 1


class EntryRefOut(Schema):
    id: UUID
    name: str
    kind: str
    kind_label: str


class CollectionItemOut(Schema):
    id: UUID
    rank: int
    note: str
    entry: EntryRefOut
