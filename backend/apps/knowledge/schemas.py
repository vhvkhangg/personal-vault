from ninja import Schema
from pydantic import ConfigDict, Field

from apps.vault.schemas import EntryOut, NameIn


class NoteIn(Schema):
    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    body: str = ""


class NotePatch(Schema):
    model_config = ConfigDict(extra="forbid")

    body: str = ""


class NoteOut(EntryOut):
    body: str
