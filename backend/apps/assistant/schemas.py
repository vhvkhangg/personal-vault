from uuid import UUID

from ninja import Schema
from pydantic import Field

from apps.assistant.selectors import SearchScope, WordsOnly


class AssistantSearchIn(Schema):
    text: str = Field(min_length=1, max_length=200)
    scope: SearchScope = SearchScope.ALL


class AssistantHitOut(Schema):
    kind: str
    id: UUID
    title: str
    location: str
    heading: int | None
    anchor: str | None
    path: str
    excerpt: str


class AssistantSearchOut(Schema):
    results: list[AssistantHitOut]
    words_only: WordsOnly | None
    note: str | None
