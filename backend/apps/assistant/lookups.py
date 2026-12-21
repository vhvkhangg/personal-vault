"""Resolve chapter appearances and neighboring Reader pages from the local index."""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from itertools import groupby
from operator import itemgetter
from unicodedata import normalize
from uuid import UUID

from django.db import transaction

from apps.assistant.selectors import excerpt, visible_chunks
from apps.reader import selectors as reader
from apps.reader.sources import IDEAVERSE_KEY, location_of
from shared.privacy import PrivacyMode
from shared.text import normalize_name

CHAPTER_FOLDER = "CORE/Cốt Truyện"

_CHAPTER_PARTS = tuple(normalize("NFC", CHAPTER_FOLDER).casefold().split("/"))
_CHAPTER_NUMBER = re.compile(r"[0-9]+(\.[0-9]+)?")
_LOG = logging.getLogger(__name__)


class Reason(StrEnum):
    LINK = "link"
    NAME = "name"


REASON_TEXTS = {
    Reason.LINK: "Có liên kết tới trang này",
    Reason.NAME: "Nhắc tên “{name}”",
}
POSSIBLE_REASON_TEXTS = {
    Reason.LINK: "Có liên kết tới một tên mà nhiều trang cùng có",
    Reason.NAME: "Nhắc tên “{name}”, tên này nhiều trang cùng có",
}
DIRECTION_TEXTS = {
    reader.LinkDirection.OUT: "trang này liên kết tới",
    reader.LinkDirection.IN: "liên kết về trang này",
    reader.LinkDirection.BOTH: "hai chiều",
}


@dataclass(frozen=True)
class Appearance:
    page_id: UUID
    title: str
    chapter: str
    heading: int | None
    path: str
    reason: Reason
    name: str | None
    excerpt: str

    @property
    def anchor(self) -> str | None:
        return f"h-{self.heading}" if self.heading is not None else None


@dataclass(frozen=True)
class PageRef:
    id: UUID
    title: str


@dataclass(frozen=True)
class _LookupPage:
    pk: UUID
    title: str
    source: str
    folder: str


@dataclass(frozen=True)
class PageLookup:
    page: _LookupPage
    location: str
    names: tuple[str, ...]
    appearances: list[Appearance]
    possible: list[Appearance]
    has_chapters: bool
    skipped: list[PageRef]
    related: list[reader.RelatedPage]
    chapter_witness: UUID | None

    @property
    def first(self) -> Appearance | None:
        return self.appearances[0] if self.appearances else None


@dataclass(frozen=True)
class _Chapter:
    page: PageRef
    written: str
    number: Decimal


@dataclass(frozen=True)
class _Evidence:
    heading: int | None
    reason: Reason
    name: str | None = None
    path: str = ""
    excerpt: str = ""


def chapter_number(value: object) -> Decimal | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return Decimal(text) if _CHAPTER_NUMBER.fullmatch(text) else None


def page_names(title: str, frontmatter: dict[str, object]) -> tuple[str, ...]:
    aliases = frontmatter.get("aliases")
    candidates = [title]
    if isinstance(aliases, str):
        candidates.append(aliases)
    elif isinstance(aliases, list):
        candidates.extend(alias for alias in aliases if isinstance(alias, str))

    names: dict[str, str] = {}
    for name in candidates:
        written = " ".join(normalize("NFC", name).split())
        key = normalize_name(written)
        if len(key) > 1:
            names.setdefault(key, written)
    return tuple(names.values())


def mentioned_name(text: str, names: Sequence[str]) -> str | None:
    if not names:
        return None
    haystack = f" {normalize_name(text)} "
    return next((name for name in names if f" {normalize_name(name)} " in haystack), None)


def _chapters(
    page_id: UUID, *, mode: PrivacyMode
) -> tuple[list[_Chapter], list[PageRef], bool, set[str]]:
    pages = (
        reader.visible_pages(mode=mode)
        .filter(source=IDEAVERSE_KEY)
        .order_by("position", "pk")
        .values_list("pk", "title", "folder", "frontmatter")
    )
    chapters: list[_Chapter] = []
    skipped: list[PageRef] = []
    shared_names: set[str] = set()
    current_is_chapter = False
    for candidate_id, title, folder, frontmatter in pages.iterator():
        if candidate_id != page_id:
            for name in page_names(title, frontmatter):
                shared_names.add(normalize_name(name))
            if title_key := normalize_name(title):
                shared_names.add(title_key)
        parts = tuple(normalize("NFC", folder).casefold().split("/"))
        if parts[: len(_CHAPTER_PARTS)] != _CHAPTER_PARTS or "chapter" not in frontmatter:
            continue
        written = frontmatter["chapter"]
        number = chapter_number(written)
        if candidate_id == page_id:
            current_is_chapter = number is not None
            continue
        page = PageRef(candidate_id, title)
        if number is None:
            skipped.append(page)
        else:
            chapters.append(_Chapter(page, written.strip(), number))
    chapters.sort(key=lambda chapter: chapter.number)
    return chapters, skipped, current_is_chapter or bool(chapters), shared_names


def _heading_order(heading: int | None) -> int:
    return -1 if heading is None else heading


def _chapter_sections(
    chapter_ids: Collection[UUID], *, mode: PrivacyMode
) -> dict[UUID, list[tuple[int | None, str, str]]]:
    rows = (
        visible_chunks(mode=mode)
        .filter(source=IDEAVERSE_KEY, page_id__in=chapter_ids)
        .order_by("page_id", "order")
        .values_list("page_id", "heading", "path", "body")
    )
    sections: dict[UUID, list[tuple[int | None, str, str]]] = {}
    for (page_id, heading), chunks in groupby(rows.iterator(), key=itemgetter(0, 1)):
        parts = list(chunks)
        sections.setdefault(page_id, []).append(
            (heading, parts[0][2] if heading is not None else "", " ".join(row[3] for row in parts))
        )
    return sections


def _select_evidence(
    chapter_ids: Collection[UUID],
    links: dict[UUID, int | None],
    sections: dict[UUID, list[tuple[int | None, str, str]]],
    *,
    match_names: Sequence[str],
    link_words: list[str],
) -> dict[UUID, _Evidence]:
    # Keep link evidence even when the section has no chunk. Only earlier mentions can replace it.
    evidence = {
        page_id: _Evidence(links[page_id], Reason.LINK)
        for page_id in chapter_ids
        if page_id in links
    }
    for page_id in chapter_ids:
        for heading, path, body in sections.get(page_id, ()):
            current = evidence.get(page_id)
            if current is not None and _heading_order(heading) > _heading_order(current.heading):
                break
            is_link = page_id in links and heading == links[page_id]
            name = None if is_link else mentioned_name(body, match_names)
            if is_link or name is not None:
                evidence[page_id] = _Evidence(
                    heading,
                    Reason.LINK if is_link else Reason.NAME,
                    name,
                    path,
                    excerpt(body, link_words if name is None else [normalize_name(name)]),
                )
                break
    return evidence


def _split_links(
    raw_links: dict[UUID, list[reader.LinkSection]], *, title_shared: bool
) -> tuple[dict[UUID, int | None], dict[UUID, int | None]]:
    certain: dict[UUID, int | None] = {}
    possible: dict[UUID, int | None] = {}
    for origin, items in raw_links.items():
        for item in items:
            is_possible = item.status is reader.LinkStatus.AMBIGUOUS or (
                item.status is reader.LinkStatus.MISSING_HEADING and title_shared
            )
            (possible if is_possible else certain).setdefault(origin, item.heading)
    return certain, possible


def _appearances(chapters: Sequence[_Chapter], evidence: dict[UUID, _Evidence]) -> list[Appearance]:
    return [
        Appearance(
            chapter.page.id,
            chapter.page.title,
            chapter.written,
            item.heading,
            item.path,
            item.reason,
            item.name,
            item.excerpt,
        )
        for chapter in chapters
        if (item := evidence.get(chapter.page.id)) is not None
    ]


def lookup_page(page_id: UUID, *, mode: PrivacyMode) -> PageLookup:
    with transaction.atomic():
        page, _ = reader.get_page(page_id, mode=mode)
        names = page_names(page.title, page.frontmatter)
        chapters, skipped, has_chapters, shared_names = _chapters(page_id, mode=mode)
        chapter_ids = [chapter.page.id for chapter in chapters]
        certain_links, possible_links = _split_links(
            reader.link_sections(page, mode=mode),
            title_shared=normalize_name(page.title) in shared_names,
        )
        certain_names = [name for name in names if normalize_name(name) not in shared_names]
        possible_names = [name for name in names if normalize_name(name) in shared_names]
        link_words = [word for name in names for word in normalize_name(name).split()]
        sections = _chapter_sections(chapter_ids, mode=mode)
        certain = _select_evidence(
            chapter_ids,
            certain_links,
            sections,
            match_names=certain_names,
            link_words=link_words,
        )
        remaining = [cid for cid in chapter_ids if cid not in certain]
        possible_evidence = _select_evidence(
            remaining,
            possible_links,
            sections,
            match_names=possible_names,
            link_words=link_words,
        )
        appearances = _appearances(chapters, certain)
        possible = _appearances(chapters, possible_evidence)
        related = reader.related_pages(page, mode=mode)
        result = PageLookup(
            _LookupPage(page.pk, page.title, page.source, page.folder),
            location_of(page.source, page.folder),
            names,
            appearances,
            possible,
            has_chapters,
            skipped,
            related,
            chapters[0].page.id if chapters else (page_id if has_chapters else None),
        )
    _LOG.info(
        "Reader lookup page=%s appearances=%d possible=%d skipped=%d related=%d",
        page_id,
        len(appearances),
        len(possible),
        len(skipped),
        len(related),
    )
    return result
