from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.assistant.selectors import WordsOnly


class AssistantSearchIn(Schema):
    text: str = Field(min_length=1, max_length=200)


class AssistantHitOut(Schema):
    page_id: UUID
    title: str
    folder: str
    source_label: str
    heading: int | None
    anchor: str | None
    path: str
    excerpt: str


class AssistantSearchOut(Schema):
    results: list[AssistantHitOut]
    words_only: WordsOnly | None
    note: str | None
