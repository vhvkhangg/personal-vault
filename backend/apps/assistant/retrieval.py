"""Select the visible context and the lookup facts for one answer."""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from django.db import transaction
from django.db.models import Q, QuerySet

from apps.assistant.adapters import Embedder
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
from apps.reader.selectors import PageNotFound, visible_pages
from apps.reader.sources import location_of
from apps.vault.selectors import (
    TagView,
    kind_label,
    list_entries,
    list_tag_groups,
    visible_entry_ids,
)
from shared.privacy import PrivacyMode
from shared.text import normalize_name

_LIMIT = 8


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


def _matching_tags(query: str, *, mode: PrivacyMode) -> tuple[tuple[TagView, ...], ...]:
    padded = f" {query} "
    matches = []
    for group in list_tag_groups(mode=mode):
        for tag in group.tags:
            key = normalize_name(tag.name)
            if len(key) > 1 and (position := padded.find(f" {key} ")) >= 0:
                matches.append((position, key, tag))
    matches.sort(key=lambda item: item[0])
    by_name: dict[str, list[TagView]] = {}
    for _, key, tag in matches:
        by_name.setdefault(key, []).append(tag)
    return tuple(tuple(tags) for tags in by_name.values())


def _pages(*, mode: PrivacyMode, include: frozenset[UUID] | None = None) -> dict[UUID, _PageSource]:
    visible = visible_pages(mode=mode)
    if include is not None:
        visible = visible.filter(pk__in=include)
    result = {}
    for page_id, title, source, folder in visible.values_list("pk", "title", "source", "folder"):
        canon = canon_of(source, folder)
        if canon is not None:
            result[page_id] = _PageSource(title, location_of(source, folder), canon)
    return result


def _section(lookup: PageLookup) -> Q:
    first = lookup.first
    return Q(page_id=first.page_id, heading=first.heading) if first else Q(pk__in=())


def _selection(
    query: str, *, mode: PrivacyMode, scope: SearchScope, page_id: UUID | None
) -> _Selection:
    if page_id is not None:
        lookup = lookup_page(page_id, mode=mode)
        pages = _pages(mode=mode, include=frozenset(row.page_id for row in lookup.related))
        candidates = scoped_chunks(mode=mode, scope=SearchScope.PAGES).exclude(body="")
        chunks = candidates.filter(Q(page_id=page_id) | Q(page_id__in=pages) | _section(lookup))
        if lookup.first and lookup.first.page_id not in pages:
            pages.update(_pages(mode=mode, include=frozenset({lookup.first.page_id})))
        page = lookup.page
        pages[page_id] = _PageSource(
            page.title, lookup.location, canon_of(page.source, page.folder) or Canon.NOT_CANON
        )
        return _Selection(chunks, pages, lookup=lookup)

    tag_groups = _matching_tags(query, mode=mode)
    pages = _pages(mode=mode) if scope in (SearchScope.ALL, SearchScope.PAGES) else {}
    entries = Q(source__in=indexed_kinds())
    for tags in tag_groups:
        # Either tag with this name qualifies; every distinct name must match.
        matching_entries = Q()
        for tag in tags:
            tagged = list_entries(mode=mode, tag_ids=[tag.id]).values("pk")
            matching_entries |= Q(page_id__in=tagged)
        entries &= matching_entries
    chunks = (
        scoped_chunks(mode=mode, scope=scope)
        .exclude(body="")
        .filter(entries | Q(page_id__in=pages))
    )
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
    mode: PrivacyMode,
    scope: SearchScope,
    page_id: UUID | None,
    embedder: Embedder,
) -> Gathered:
    query = normalize_name(question)
    try:
        with transaction.atomic():
            eligible = _selection(query, mode=mode, scope=scope, page_id=page_id)
        vector = query_vector(
            query, mode=mode, embedder=embedder, candidates=eligible.chunks, timeout=120
        )
        with transaction.atomic():
            selected = _selection(query, mode=mode, scope=scope, page_id=page_id)
            ranked = rank_chunks(query, mode=mode, candidates=selected.chunks, vector=vector)
            lookup = selected.lookup
            chunks = _page_chunks(selected, ranked.hits, lookup) if lookup else ranked.hits[:_LIMIT]
            sources = tuple(_source(n, chunk, selected.pages) for n, chunk in enumerate(chunks, 1))
            facts, fact_pages = (
                _facts(lookup, sources, selected.pages) if lookup else ((), frozenset())
            )
    except PageNotFound:
        return Gathered()
    page_title = lookup.page.title if lookup else None
    sources, facts = fit_prompt(question, sources, facts, page_title=page_title)
    chunks = chunks[: len(sources)]
    return Gathered(
        sources,
        facts,
        tuple(tags[0].name for tags in selected.tag_groups),
        ranked.words_only,
        fact_pages,
        frozenset(tag.id for tags in selected.tag_groups for tag in tags),
        frozenset((chunk.pk, chunk.sha256) for chunk in chunks),
        vector.failure_status,
    )


def context_visible(
    sources: Iterable[Source],
    *,
    mode: PrivacyMode,
    page_ids: frozenset[UUID],
    tag_ids: frozenset[UUID],
    revisions: frozenset[tuple[UUID, str]],
) -> bool:
    """Also recheck pages and tags that supplied facts without becoming citations."""
    sources = tuple(sources)
    pages = page_ids | {source.id for source in sources if source.kind == "page"}
    entries = {source.id for source in sources if source.kind != "page"}
    with transaction.atomic():
        if pages and visible_pages(mode=mode).filter(pk__in=pages).count() != len(pages):
            return False
        if entries and visible_entry_ids(mode=mode).filter(pk__in=entries).count() != len(entries):
            return False
        if mode is not PrivacyMode.PRIVATE and revisions:
            # A still-visible entry can lose public context, such as its last assignment
            # of a tag. An answer from the superseded chunk can still contain that text.
            current = visible_chunks(mode=mode).filter(pk__in=[pk for pk, _ in revisions])
            if set(current.values_list("pk", "sha256")) != revisions:
                return False
        return not tag_ids or tag_ids <= {
            tag.id for group in list_tag_groups(mode=mode) for tag in group.tags
        }
