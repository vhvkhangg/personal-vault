from ninja import Schema
from pydantic import ConfigDict, Field

from apps.vault.schemas import EntryOut, NameIn
from shared.privacy import Sensitivity


class NoteIn(Schema):
    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    body: str = ""
    nsfw: bool = False
    sensitivity_override: Sensitivity | None = None


class NotePatch(Schema):
    model_config = ConfigDict(extra="forbid")

    body: str = ""


class NoteOut(EntryOut):
    body: str
