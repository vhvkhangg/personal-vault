from datetime import datetime
from uuid import UUID

from ninja import Schema
from pydantic import Field, field_validator

from apps.assistant.answers import EMPTY_QUESTION, AnswerState, InvalidQuestion
from apps.assistant.lookups import Reason
from apps.assistant.prompts import Canon
from apps.assistant.selectors import SearchScope, WordsOnly
from apps.reader.selectors import LinkDirection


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


class PageRefOut(Schema):
    id: UUID
    title: str


class AppearanceOut(Schema):
    page_id: UUID
    title: str
    chapter: str
    heading: int | None
    anchor: str | None
    path: str
    reason: Reason
    name: str | None
    excerpt: str


class RelatedPageOut(Schema):
    page_id: UUID
    title: str
    location: str
    direction: LinkDirection


class LookupOut(Schema):
    names: list[str]
    first: AppearanceOut | None
    appearances: list[AppearanceOut]
    has_chapters: bool
    skipped: list[PageRefOut]
    related: list[RelatedPageOut]


class AnswerAskIn(Schema):
    question: str = Field(min_length=1, max_length=500)
    scope: SearchScope = SearchScope.ALL
    page_id: UUID | None = None

    @field_validator("question", mode="before")
    @classmethod
    def empty_question(cls, value: object) -> object:
        if value == "":
            raise InvalidQuestion(EMPTY_QUESTION)
        return value


class AnswerSourceOut(Schema):
    number: int
    kind: str
    id: UUID
    title: str
    location: str
    heading: int | None
    anchor: str | None
    path: str
    canon: Canon
    cited: bool


class AnswerOut(Schema):
    id: UUID
    question: str
    scope: SearchScope
    page_id: UUID | None
    state: AnswerState
    state_text: str
    elapsed_seconds: int
    text: str
    citations: list[AnswerSourceOut]
    tags: tuple[str, ...]
    words_only: WordsOnly | None
    note: str | None
    problem: str | None


class AnswerListOut(Schema):
    id: UUID
    question: str
    state: AnswerState
    created: datetime
