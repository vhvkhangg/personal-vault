from typing import Any
from uuid import UUID

from ninja import Schema
from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from apps.collection import selectors
from apps.collection.models import Collection
from apps.vault.schemas import MAX_TAG_FILTER, EntryOut, NameIn
from shared.privacy import request_mode


class CollectionFilters(Schema):
    tags: list[UUID] = Field(default_factory=list, max_length=MAX_TAG_FILTER)
    favorite: bool | None = None


class CollectionIn(Schema):
    """No `nsfw` key: the path says the mark (`/api/nsfw/…` creates NSFW ones)."""

    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    description: SkipValidation[str] = ""
    # The conditions of one that fills itself; null: by hand. The service checks them.
    rule: SkipValidation[dict[str, Any] | None] = None


class CollectionPatch(BaseModel):
    model_config = ConfigDict(extra="allow")

    description: SkipValidation[str] = ""
    rule: SkipValidation[dict[str, Any] | None] = None


class CollectionOut(EntryOut):
    description: str
    item_count: int

    @staticmethod
    def resolve_item_count(row: Collection, context: Any) -> int:
        # Here, so that only the rows of the page answered are counted.
        return selectors.count_items(row, mode=request_mode(context["request"]))


class HeldInOut(Schema):
    id: UUID
    name: str
    filled: bool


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
    id: UUID | None  # null in a collection that fills itself
    rank: int
    note: str
    entry: EntryRefOut
