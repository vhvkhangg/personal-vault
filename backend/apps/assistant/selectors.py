"""Search visible chunks and return their best matching pages and entries."""

from dataclasses import dataclass
from enum import StrEnum
from heapq import nsmallest
from math import sumprod
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q, QuerySet

from apps.assistant.adapters import (
    Embedder,
    EmbedModelMissing,
    OllamaBusy,
    OllamaError,
    OllamaFailed,
    OllamaNotConfigured,
    OllamaUnavailable,
    UnconfiguredEmbedder,
    unpack,
    words_match,
)
from apps.assistant.chunking import query_text
from apps.assistant.entry_sources import indexed_kinds
from apps.assistant.models import Chunk
from apps.reader.selectors import visible_pages
from apps.reader.sources import location_of
from apps.vault.selectors import kind_label, visible_entry_ids
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import normalize_name


class WordsOnly(StrEnum):
    NO_VECTORS = "no_vectors"
    NOT_CONFIGURED = "not_configured"
    UNAVAILABLE = "unavailable"
    BUSY = "busy"
    MODEL_MISSING = "model_missing"
    FAILED = "failed"


class SearchScope(StrEnum):
    ALL = "all"
    PAGES = "pages"
    FICTION = "fiction.fiction"
    FILM = "film.film"
    PLACE = "location.place"


def scope_options() -> tuple[tuple[str, str], ...]:
    return (
        (SearchScope.ALL, "Tất cả"),
        (SearchScope.PAGES, "Trang vault"),
        *((kind, kind_label(kind)) for kind in indexed_kinds()),
    )


def empty_message(scope: SearchScope) -> str:
    if scope is SearchScope.ALL:
        return "Không tìm thấy kết quả nào. Thử từ khác."
    return (
        f"Không tìm thấy kết quả nào trong {dict(scope_options())[scope]}. "
        "Thử từ khác hoặc chọn “Tất cả”."
    )


@dataclass(frozen=True)
class ChunkSearch:
    hits: list[Chunk]
    words_only: WordsOnly | None


@dataclass(frozen=True)
class _QueryVector:
    values: list[float] | None
    words_only: WordsOnly | None
    failure_status: int | None = None


@dataclass(frozen=True)
class SearchHit:
    kind: str
    id: UUID
    title: str
    location: str
    heading: int | None
    path: str
    excerpt: str

    @property
    def anchor(self) -> str | None:
        return f"h-{self.heading}" if self.heading is not None else None


@dataclass(frozen=True)
class VaultSearch:
    results: list[SearchHit]
    words_only: WordsOnly | None


@dataclass(frozen=True)
class IndexCounts:
    chunks: int
    pages: int
    entries: int
    with_vector: int


def visible_chunks(*, mode: PrivacyMode) -> QuerySet[Chunk]:
    entry_sources = Q(source__in=indexed_kinds())
    chunks = Chunk.objects.filter(
        (entry_sources & Q(page_id__in=visible_entry_ids(mode=mode)))
        | (~entry_sources & Q(page_id__in=visible_pages(mode=mode).values("pk")))
    )
    if mode is not PrivacyMode.PRIVATE:
        return chunks.filter(sensitivity=Sensitivity.PUBLIC)
    return chunks


def _current_vectors() -> Q:
    return Q(vector__isnull=False, vector_model=settings.EMBED_MODEL)


def index_counts(*, mode: PrivacyMode) -> IndexCounts:
    entry_sources = Q(source__in=indexed_kinds())
    counts = visible_chunks(mode=mode).aggregate(
        chunks=Count("pk"),
        pages=Count("page_id", distinct=True, filter=~entry_sources),
        entries=Count("page_id", distinct=True, filter=entry_sources),
        with_vector=Count("pk", filter=_current_vectors()),
    )
    return IndexCounts(counts["chunks"], counts["pages"], counts["entries"], counts["with_vector"])


def note_for(words_only: WordsOnly | None) -> str | None:
    match words_only:
        case WordsOnly.NO_VECTORS:
            return "Chỉ tìm theo từ: chưa có vector. Bấm “Tính vector”."
        case WordsOnly.NOT_CONFIGURED:
            return "Chỉ tìm theo từ: chưa đặt Ollama cho app này."
        case WordsOnly.UNAVAILABLE:
            return "Chỉ tìm theo từ: không kết nối được Ollama. Mở Ollama rồi tìm lại."
        case WordsOnly.BUSY:
            return (
                "Chỉ tìm theo từ: Ollama trả lời chậm (đang bận hoặc đang nạp model). "
                "Thử lại sau ít phút."
            )
        case WordsOnly.MODEL_MISSING:
            return (
                f"Chỉ tìm theo từ: Ollama chưa có model {settings.EMBED_MODEL}. "
                f"Mở PowerShell, chạy: ollama pull {settings.EMBED_MODEL}"
            )
        case WordsOnly.FAILED:
            return "Chỉ tìm theo từ: Ollama báo lỗi. Thử lại sau."
        case None:
            return None


def _reason(error: OllamaError) -> WordsOnly:
    match error:
        case OllamaNotConfigured():
            return WordsOnly.NOT_CONFIGURED
        case OllamaBusy():
            return WordsOnly.BUSY
        case OllamaUnavailable():
            return WordsOnly.UNAVAILABLE
        case EmbedModelMissing():
            return WordsOnly.MODEL_MISSING
        case _:
            return WordsOnly.FAILED


def query_message(text: str) -> str | None:
    normalized = normalize_name(text)
    if max(len(text), len(normalized)) > 200:
        return "Gõ ngắn hơn (tối đa 200 ký tự)."
    if not any(char.isalnum() for char in normalized):
        return "Gõ từ cần tìm."
    return None


def _scoped(chunks: QuerySet[Chunk], scope: SearchScope) -> QuerySet[Chunk]:
    if scope is SearchScope.PAGES:
        return chunks.exclude(source__in=indexed_kinds())
    if scope is SearchScope.ALL:
        return chunks
    return chunks.filter(source=scope)


def scoped_chunks(*, mode: PrivacyMode, scope: SearchScope) -> QuerySet[Chunk]:
    return _scoped(visible_chunks(mode=mode), scope)


def query_vector(
    query: str,
    *,
    mode: PrivacyMode,
    embedder: Embedder,
    candidates: QuerySet[Chunk],
    timeout: float,
) -> _QueryVector:
    if isinstance(embedder, UnconfiguredEmbedder):
        return _QueryVector(None, WordsOnly.NOT_CONFIGURED)
    if mode is not PrivacyMode.PRIVATE:
        candidates = candidates.filter(sensitivity=Sensitivity.PUBLIC)
    if not candidates.filter(_current_vectors()).exists():
        return _QueryVector(None, WordsOnly.NO_VECTORS)
    try:
        response = embedder.embed([query_text(query, model=settings.EMBED_MODEL)], timeout=timeout)
        if len(response) != 1 or not response[0]:
            raise OllamaFailed(0)
    except OllamaError as error:
        status = error.status if isinstance(error, OllamaFailed) else None
        return _QueryVector(None, _reason(error), status)
    return _QueryVector(response[0], None)


def _meaning(vector: list[float], candidates: list[Chunk]) -> list[int]:
    scores: list[tuple[float, int]] = []
    for chunk in candidates:
        if chunk.vector is None:
            continue
        stored = unpack(chunk.vector)
        if len(vector) == len(stored):
            scores.append((-sumprod(vector, stored), chunk.number))
    if not scores:
        raise OllamaFailed(0)
    return [number for _, number in nsmallest(50, scores)]


def _fuse(words: list[int], meaning: list[int]) -> list[int]:
    word_ranks = {number: rank for rank, number in enumerate(words, 1)}
    meaning_ranks = {number: rank for rank, number in enumerate(meaning, 1)}

    def rank_key(number: int) -> tuple[float, int, int]:
        word = word_ranks.get(number)
        semantic = meaning_ranks.get(number)
        score = (1 / (60 + word) if word is not None else 0) + (
            1 / (60 + semantic) if semantic is not None else 0
        )
        return -score, word if word is not None else 51, number

    return sorted(word_ranks.keys() | meaning_ranks.keys(), key=rank_key)


def rank_chunks(
    query: str, *, mode: PrivacyMode, candidates: QuerySet[Chunk], vector: _QueryVector
) -> ChunkSearch:
    chunks = visible_chunks(mode=mode)
    words = words_match(
        query, public=mode is not PrivacyMode.PRIVATE, visible=chunks, ranked=candidates
    )
    by_number = candidates.defer("vector").in_bulk(words, field_name="number")
    meaning: list[int] = []
    words_only = vector.words_only
    if words_only not in (WordsOnly.NO_VECTORS, WordsOnly.NOT_CONFIGURED):
        # Recheck visibility after Ollama so a hide during the call cannot affect the
        # final rank, the 50-chunk limit or the result's vector status.
        eligible = candidates.filter(_current_vectors())
        if vector.values is not None:
            with_vectors = list(eligible)
            if not with_vectors:
                words_only = WordsOnly.NO_VECTORS
            else:
                try:
                    meaning = _meaning(vector.values, with_vectors)
                except OllamaError as error:
                    words_only = _reason(error)
                else:
                    by_number.update((chunk.number, chunk) for chunk in with_vectors)
        elif not eligible.exists():
            words_only = WordsOnly.NO_VECTORS
    return ChunkSearch([by_number[number] for number in _fuse(words, meaning)], words_only)


def search_chunks(
    text: str, *, mode: PrivacyMode, embedder: Embedder, scope: SearchScope
) -> ChunkSearch:
    if query_message(text) is not None:
        return ChunkSearch([], None)
    query = normalize_name(text)
    candidates = scoped_chunks(mode=mode, scope=scope)
    vector = query_vector(query, mode=mode, embedder=embedder, candidates=candidates, timeout=10)
    with transaction.atomic():
        return rank_chunks(query, mode=mode, candidates=candidates, vector=vector)


def excerpt(body: str, words: list[str]) -> str:
    text = body.replace("\n", " ")
    folded = text.casefold()
    start = 0
    positions = [position for word in words if (position := folded.find(word)) != -1]
    if positions:
        first = min(positions)
        if len(text) != len(folded):
            # Translate a casefold offset back to the original characters.
            remaining = first
            for offset, character in enumerate(text):
                remaining -= len(character.casefold())
                if remaining < 0:
                    first = offset
                    break
        start = max(0, first - 60)
        if start and text[start - 1] != " ":
            space = text.find(" ", start, first)
            if space != -1:
                start = space + 1
    end = start + 200
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def _results(hits: list[Chunk], query: str, *, mode: PrivacyMode) -> list[SearchHit]:
    entries = indexed_kinds()
    pages = visible_pages(mode=mode).in_bulk(
        [hit.page_id for hit in hits if hit.source not in entries]
    )
    words = query.split()
    best: dict[tuple[str, UUID], SearchHit] = {}
    for hit in hits:
        if hit.source in entries:
            kind, title, location = hit.source, hit.title, kind_label(hit.source)
        else:
            page = pages.get(hit.page_id)
            if page is None:
                continue
            kind, title = "page", page.title
            location = location_of(page.source, page.folder)
        key = (kind, hit.page_id)
        if key not in best:
            best[key] = SearchHit(
                kind, hit.page_id, title, location, hit.heading, hit.path, excerpt(hit.body, words)
            )
    return sorted(best.values(), key=lambda hit: normalize_name(hit.title) != query)[:20]


def search_vault(
    text: str, *, mode: PrivacyMode, embedder: Embedder, scope: SearchScope
) -> VaultSearch:
    if query_message(text) is not None:
        return VaultSearch([], None)
    query = normalize_name(text)
    candidates = scoped_chunks(mode=mode, scope=scope)
    vector = query_vector(query, mode=mode, embedder=embedder, candidates=candidates, timeout=10)
    with transaction.atomic():
        matches = rank_chunks(query, mode=mode, candidates=candidates, vector=vector)
        return VaultSearch(_results(matches.hits, query, mode=mode), matches.words_only)
