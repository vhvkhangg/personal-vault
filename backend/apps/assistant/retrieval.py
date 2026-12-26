"""Select the visible context and the lookup facts for one answer. Entries and tags are
read as PUBLIC, whatever the mode of the request: the AI reads no NSFW entry."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import groupby
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet

from apps.assistant.adapters import Embedder
from apps.assistant.chunking import MAX_CHUNK
from apps.assistant.entry_sources import indexed_kinds
from apps.assistant.lookups import PageLookup, lookup_page
from apps.assistant.models import Chunk
from apps.assistant.prompts import Canon, canon_of, fit_prompt
from apps.assistant.selectors import (
    SearchScope,
    WordsOnly,
    query_vector,
    rank_chunks,
    scoped_chunks,
    visible_chunks,
)
from apps.reader.selectors import PageNotFound, all_pages
from apps.reader.sources import location_of
from apps.vault.selectors import (
    TagView,
    kind_label,
    list_entries,
    list_tag_groups,
    visible_entry_ids,
)
from shared.privacy import PrivacyMode
from shared.text import has_cjk, normalize_name

_LIMIT = 8


@dataclass(frozen=True)
class SourceLimits:
    only_canon: bool = False
    must_have: tuple[str, ...] = ()
    must_not_have: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        parts: list[str] = []
        if self.only_canon:
            parts.append("chỉ canon")
        if self.must_have:
            words = ", ".join(f"“{word}”" for word in self.must_have)
            parts.append(f"phải có {words}")
        if self.must_not_have:
            words = ", ".join(f"“{word}”" for word in self.must_not_have)
            parts.append(f"không có {words}")
        return f"Giới hạn: {'; '.join(parts)}." if parts else ""


NO_LIMITS = SourceLimits()


@dataclass(frozen=True)
class Source:
    number: int
    kind: str
    id: UUID
    title: str
    location: str
    heading: int | None
    path: str
    body: str
    canon: Canon

    @property
    def anchor(self) -> str | None:
        return f"h-{self.heading}" if self.heading is not None else None


@dataclass(frozen=True)
class Gathered:
    sources: tuple[Source, ...] = ()
    facts: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    words_only: WordsOnly | None = None
    fact_pages: frozenset[UUID] = frozenset()
    tag_ids: frozenset[UUID] = frozenset()
    revisions: frozenset[tuple[UUID, str]] = frozenset()
    embed_failure_status: int | None = None


@dataclass(frozen=True)
class _PageSource:
    title: str
    location: str
    canon: Canon


@dataclass(frozen=True)
class _Selection:
    chunks: QuerySet[Chunk]
    pages: dict[UUID, _PageSource]
    tag_groups: tuple[tuple[TagView, ...], ...] = ()
    lookup: PageLookup | None = None


def _matching_tags(query: str) -> tuple[tuple[TagView, ...], ...]:
    padded = f" {query} "
    matches = []
    for group in list_tag_groups(mode=PrivacyMode.PUBLIC):
        for tag in group.tags:
            key = normalize_name(tag.name)
            if len(key) > 1 and (position := padded.find(f" {key} ")) >= 0:
                matches.append((position, key, tag))
    matches.sort(key=lambda item: item[0])
    by_name: dict[str, list[TagView]] = {}
    for _, key, tag in matches:
        by_name.setdefault(key, []).append(tag)
    return tuple(tuple(tags) for tags in by_name.values())


def _pages(
    *, include: frozenset[UUID] | None = None, only_canon: bool = False
) -> dict[UUID, _PageSource]:
    pages = all_pages()
    if include is not None:
        pages = pages.filter(pk__in=include)
    result = {}
    for page_id, title, source, folder in pages.values_list("pk", "title", "source", "folder"):
        canon = canon_of(source, folder)
        if canon is not None and (not only_canon or canon is Canon.CANON):
            result[page_id] = _PageSource(title, location_of(source, folder), canon)
    return result


def _section(lookup: PageLookup) -> Q:
    first = lookup.first
    return Q(page_id=first.page_id, heading=first.heading) if first else Q(pk__in=())


def _has_phrase(phrase: str, texts: Sequence[str]) -> bool:
    if has_cjk(phrase):
        return any(phrase in text for text in texts)
    needle = f" {phrase} "
    return any(needle in f" {text} " for text in texts)


def _join_bodies(bodies: Sequence[str]) -> str:
    parts: list[str] = []
    for index, body in enumerate(bodies):
        if index:
            previous = bodies[index - 1]
            if not (len(previous) == MAX_CHUNK and " " not in previous and "\n" not in previous):
                parts.append(" ")
        parts.append(body)
    return "".join(parts)


def _matching_pages(candidates: QuerySet[Chunk], limits: SourceLimits) -> set[UUID]:
    must_have = tuple(normalize_name(word) for word in limits.must_have)
    must_not_have = tuple(normalize_name(word) for word in limits.must_not_have)
    rows = candidates.order_by("page_id", "order").values_list("page_id", "title", "path", "body")
    matched: set[UUID] = set()
    for page_id, group in groupby(rows, key=lambda row: row[0]):
        titles: dict[str, None] = {}
        paths: dict[str, None] = {}
        bodies: list[str] = []
        for _, title, path, body in group:
            if title:
                titles[title] = None
            if path:
                paths[path] = None
            if body:
                bodies.append(body)
        texts = tuple(
            text for raw in (*titles, *paths, _join_bodies(bodies)) if (text := normalize_name(raw))
        )
        if all(_has_phrase(phrase, texts) for phrase in must_have) and not any(
            _has_phrase(phrase, texts) for phrase in must_not_have
        ):
            matched.add(page_id)
    return matched


def _selection(
    query: str,
    *,
    scope: SearchScope,
    page_id: UUID | None,
    limits: SourceLimits,
) -> _Selection:
    if page_id is not None:
        lookup = lookup_page(page_id)
        page = lookup.page
        page_canon = canon_of(page.source, page.folder)
        if limits.only_canon and page_canon is not Canon.CANON:
            raise PageNotFound
        pages = _pages(
            include=frozenset(row.page_id for row in lookup.related),
            only_canon=limits.only_canon,
        )
        candidates = scoped_chunks(scope=SearchScope.PAGES).exclude(body="")
        chunks = candidates.filter(Q(page_id=page_id) | Q(page_id__in=pages) | _section(lookup))
        if lookup.first and lookup.first.page_id not in pages:
            pages.update(_pages(include=frozenset({lookup.first.page_id})))
        pages[page_id] = _PageSource(page.title, lookup.location, page_canon or Canon.NOT_CANON)
        return _Selection(chunks, pages, lookup=lookup)

    tag_groups = _matching_tags(query)
    pages = (
        _pages(only_canon=limits.only_canon)
        if scope in (SearchScope.ALL, SearchScope.PAGES)
        else {}
    )
    entries = Q(source__in=indexed_kinds())
    for tags in tag_groups:
        # Either tag with this name qualifies; every distinct name must match.
        matching_entries = Q()
        for tag in tags:
            tagged = list_entries(mode=PrivacyMode.PUBLIC, tag_ids=[tag.id]).values("pk")
            matching_entries |= Q(page_id__in=tagged)
        entries &= matching_entries
    candidates = scoped_chunks(scope=scope).filter(entries | Q(page_id__in=pages))
    if limits.must_have or limits.must_not_have:
        candidates = candidates.filter(page_id__in=_matching_pages(candidates, limits))
    chunks = candidates.exclude(body="")
    return _Selection(chunks, pages, tag_groups)


def _source(number: int, chunk: Chunk, pages: dict[UUID, _PageSource]) -> Source:
    if chunk.source in indexed_kinds():
        kind, title, location, canon = (
            chunk.source,
            chunk.title,
            kind_label(chunk.source),
            Canon.CANON,
        )
    else:
        page = pages[chunk.page_id]
        kind, title, location, canon = "page", page.title, page.location, page.canon
    return Source(
        number, kind, chunk.page_id, title, location, chunk.heading, chunk.path, chunk.body, canon
    )


def _page_chunks(selection: _Selection, hits: list[Chunk], lookup: PageLookup) -> list[Chunk]:
    first = list(selection.chunks.filter(_section(lookup)).defer("vector").order_by("order")[:2])
    page_id = lookup.page.pk
    page = [hit for hit in hits if hit.page_id == page_id][:5]
    if len(page) < 5:
        # A page-scoped question may use pronouns and match none of the page's words.
        page.extend(
            selection.chunks.filter(page_id=page_id)
            .exclude(pk__in=[hit.pk for hit in page])
            .defer("vector")
            .order_by("order")[: 5 - len(page)]
        )
    first_section = (lookup.first.page_id, lookup.first.heading) if lookup.first else None
    related_ids = {row.page_id for row in lookup.related}
    related = [
        hit
        for hit in hits
        if hit.page_id in related_ids and (hit.page_id, hit.heading) != first_section
    ]
    return (first + page + related)[:_LIMIT]


def _facts(
    lookup: PageLookup, sources: tuple[Source, ...], pages: dict[UUID, _PageSource]
) -> tuple[tuple[str, ...], frozenset[UUID]]:
    first = lookup.first
    title = lookup.page.title
    dependencies = {row.page_id for row in (*lookup.appearances, *lookup.possible)}
    lines: list[str] = []
    if first:
        path = f", mục “{first.path}”" if first.path else ""
        mark = (
            " [1]"
            if sources and (sources[0].id, sources[0].heading) == (first.page_id, first.heading)
            else ""
        )
        chapters = ", ".join(f"Chương {row.chapter}" for row in lookup.appearances)
        lines.extend(
            [
                f"{title} xuất hiện lần đầu trong Cốt Truyện ở Chương {first.chapter}{path}{mark}.",
                f"Có trong {len(lookup.appearances)} chương: {chapters}.",
            ]
        )
    if lookup.possible:
        possible_chapters = ", ".join(f"Chương {row.chapter}" for row in lookup.possible)
        lines.append(
            f"Có thể {title} có trong {len(lookup.possible)} chương khác, "
            f"chưa chắc vì tên này có ở nhiều trang: {possible_chapters}."
        )
    elif not first:
        if lookup.has_chapters:
            lines.append(f"Chưa thấy {title} trong chương nào.")
            if lookup.chapter_witness is not None:
                dependencies.add(lookup.chapter_witness)
        else:
            lines.append(
                f"Cốt Truyện chưa có chương nào, nên chưa biết {title} "
                "xuất hiện lần đầu ở chương nào."
            )
    related = [row for row in lookup.related if row.page_id in pages]
    if related:
        lines.append(f"Trang liên quan một bước: {', '.join(row.title for row in related)}.")
        dependencies.update(row.page_id for row in related)
    return tuple(lines), frozenset(dependencies)


def gather_sources(
    question: str,
    *,
    scope: SearchScope,
    page_id: UUID | None,
    embedder: Embedder,
    limits: SourceLimits = NO_LIMITS,
) -> Gathered:
    query = normalize_name(question)
    try:
        with transaction.atomic():
            eligible = _selection(query, scope=scope, page_id=page_id, limits=limits)
        vector = query_vector(query, embedder=embedder, candidates=eligible.chunks, timeout=120)
        with transaction.atomic():
            selected = _selection(query, scope=scope, page_id=page_id, limits=limits)
            ranked = rank_chunks(query, candidates=selected.chunks, vector=vector)
            lookup = selected.lookup
            chunks = _page_chunks(selected, ranked.hits, lookup) if lookup else ranked.hits[:_LIMIT]
            sources = tuple(_source(n, chunk, selected.pages) for n, chunk in enumerate(chunks, 1))
            facts, fact_pages = (
                _facts(lookup, sources, selected.pages) if lookup else ((), frozenset())
            )
            words_only = ranked.words_only
            evidence: tuple[UUID, str] | None = None
            if not chunks:
                evidence = selected.chunks.order_by("number").values_list("pk", "sha256").first()
                if evidence is None:
                    words_only = None
    except PageNotFound:
        return Gathered()
    page_title = lookup.page.title if lookup else None
    sources, facts = fit_prompt(question, sources, facts, page_title=page_title)
    chunks = chunks[: len(sources)]
    revisions = frozenset((chunk.pk, chunk.sha256) for chunk in chunks)
    if evidence is not None and words_only is not None:
        # The words-only note implies something passed; hide the job if that piece changes.
        revisions = frozenset({evidence})
    return Gathered(
        sources,
        facts,
        tuple(tags[0].name for tags in selected.tag_groups),
        words_only,
        fact_pages,
        frozenset(tag.id for tags in selected.tag_groups for tag in tags),
        revisions,
        vector.failure_status,
    )


def context_visible(
    sources: Iterable[Source],
    *,
    page_ids: frozenset[UUID],
    tag_ids: frozenset[UUID],
    revisions: frozenset[tuple[UUID, str]],
) -> bool:
    """Also recheck pages and tags that supplied facts without becoming citations."""
    sources = tuple(sources)
    pages = page_ids | {source.id for source in sources if source.kind == "page"}
    entries = {source.id for source in sources if source.kind != "page"}
    with transaction.atomic():
        if pages and all_pages().filter(pk__in=pages).count() != len(pages):
            return False
        shown = visible_entry_ids(mode=PrivacyMode.PUBLIC)
        if entries and shown.filter(pk__in=entries).count() != len(entries):
            return False
        if revisions:
            # A still-visible entry can lose text, such as its last assignment of a tag.
            # An answer from the superseded chunk can still contain that text.
            current = visible_chunks().filter(pk__in=[pk for pk, _ in revisions])
            if set(current.values_list("pk", "sha256")) != revisions:
                return False
        return not tag_ids or tag_ids <= {
            tag.id for group in list_tag_groups(mode=PrivacyMode.PUBLIC) for tag in group.tags
        }
