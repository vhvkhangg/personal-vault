from __future__ import annotations

from datetime import datetime
from uuid import UUID

from ninja import Schema

from shared.markdown.frontmatter import YamlValue


class ErrorOut(Schema):
    detail: str


class ReaderPageRefOut(Schema):
    id: UUID
    title: str


class ReaderFolderOut(Schema):
    name: str
    folders: list[ReaderFolderOut]
    pages: list[ReaderPageRefOut]


class ReaderSourceOut(Schema):
    key: str
    label: str
    folders: list[ReaderFolderOut]
    pages: list[ReaderPageRefOut]


class TreeOut(Schema):
    sources: list[ReaderSourceOut]


class HeadingOut(Schema):
    order: int
    level: int
    text: str
    anchor: str


class BacklinkOut(Schema):
    page_id: UUID
    title: str
    folder: str
    count: int


class PageOut(ReaderPageRefOut):
    source: str
    source_label: str
    folder: str
    modified_at: datetime
    frontmatter: dict[str, YamlValue]
    problems: list[str]
    html: str | None
    headings: list[HeadingOut]
    backlinks: list[BacklinkOut]
