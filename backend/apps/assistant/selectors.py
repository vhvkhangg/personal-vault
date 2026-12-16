"""Search visible chunks and project their best matches into Reader pages."""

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
    OllamaError,
    OllamaFailed,
    OllamaNotConfigured,
    OllamaUnavailable,
    UnconfiguredEmbedder,
    unpack,
    words_match,
)
from apps.assistant.models import Chunk
from apps.reader.selectors import visible_pages
from apps.reader.sources import label_of
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import normalize_name


class WordsOnly(StrEnum):
    NO_VECTORS = "no_vectors"
    NOT_CONFIGURED = "not_configured"
    UNAVAILABLE = "unavailable"
    MODEL_MISSING = "model_missing"
    FAILED = "failed"


@dataclass(frozen=True)
class ChunkSearch:
    hits: list[Chunk]
    words_only: WordsOnly | None


@dataclass(frozen=True)
class PageHit:
    page_id: UUID
    title: str
    folder: str
    source_label: str
    heading: int | None
    path: str
    excerpt: str

    @property
    def anchor(self) -> str | None:
        return f"h-{self.heading}" if self.heading is not None else None

    @property
    def location(self) -> str:
        return " / ".join((self.source_label, *filter(None, self.folder.split("/"))))


@dataclass(frozen=True)
class PageSearch:
    results: list[PageHit]
    words_only: WordsOnly | None


@dataclass(frozen=True)
class IndexCounts:
    chunks: int
    pages: int
    with_vector: int


def visible_chunks(*, mode: PrivacyMode) -> QuerySet[Chunk]:
    chunks = Chunk.objects.filter(page_id__in=visible_pages(mode=mode).values("pk"))
    if mode is not PrivacyMode.PRIVATE:
        return chunks.filter(sensitivity=Sensitivity.PUBLIC)
    return chunks


def _current_vectors() -> Q:
    return Q(vector__isnull=False, vector_model=settings.EMBED_MODEL)


def index_counts(*, mode: PrivacyMode) -> IndexCounts:
    counts = visible_chunks(mode=mode).aggregate(
        chunks=Count("pk"),
        pages=Count("page_id", distinct=True),
        with_vector=Count("pk", filter=_current_vectors()),
    )
    return IndexCounts(counts["chunks"], counts["pages"], counts["with_vector"])


def note_for(words_only: WordsOnly | None) -> str | None:
    match words_only:
        case WordsOnly.NO_VECTORS:
            return "Chỉ tìm theo từ: chưa có vector. Bấm “Tính vector”."
        case WordsOnly.NOT_CONFIGURED:
            return "Chỉ tìm theo từ: chưa đặt Ollama cho app này."
        case WordsOnly.UNAVAILABLE:
            return "Chỉ tìm theo từ: không kết nối được Ollama. Mở Ollama rồi tìm lại."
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


@transaction.atomic
def _candidates(
    query: str, *, mode: PrivacyMode, meaning: bool
) -> tuple[list[int], dict[int, Chunk], list[Chunk]]:
    chunks = visible_chunks(mode=mode)
    words = words_match(query, public=mode is not PrivacyMode.PRIVATE, visible=chunks)
    by_number = chunks.defer("vector").in_bulk(words, field_name="number")
    vectors = list(chunks.filter(_current_vectors())) if meaning else []
    return words, by_number, vectors


def _meaning(query: str, embedder: Embedder, candidates: list[Chunk]) -> list[int]:
    response = embedder.embed([query], timeout=10)
    if len(response) != 1 or not response[0]:
        raise OllamaFailed(0)
    vector = response[0]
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


def search_chunks(text: str, *, mode: PrivacyMode, embedder: Embedder) -> ChunkSearch:
    if query_message(text) is not None:
        return ChunkSearch([], None)
    query = normalize_name(text)
    configured = not isinstance(embedder, UnconfiguredEmbedder)
    words, by_number, vectors = _candidates(query, mode=mode, meaning=configured)
    meaning: list[int] = []
    words_only: WordsOnly | None = None
    if not configured:
        words_only = WordsOnly.NOT_CONFIGURED
    elif not vectors:
        words_only = WordsOnly.NO_VECTORS
    else:
        try:
            meaning = _meaning(query, embedder, vectors)
        except OllamaError as error:
            words_only = _reason(error)
        else:
            by_number.update((chunk.number, chunk) for chunk in vectors)
    return ChunkSearch([by_number[number] for number in _fuse(words, meaning)], words_only)


def _excerpt(body: str, words: list[str]) -> str:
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


def search_pages(text: str, *, mode: PrivacyMode, embedder: Embedder) -> PageSearch:
    matches = search_chunks(text, mode=mode, embedder=embedder)
    best: dict[UUID, Chunk] = {}
    for hit in matches.hits:
        best.setdefault(hit.page_id, hit)
    pages = visible_pages(mode=mode).in_bulk(best)
    query = normalize_name(text)
    ordered = sorted(
        (page_id for page_id in best if page_id in pages),
        key=lambda page_id: normalize_name(pages[page_id].title) != query,
    )
    words = query.split()
    results = []
    for page_id in ordered[:20]:
        page, chunk = pages[page_id], best[page_id]
        results.append(
            PageHit(
                page_id,
                page.title,
                page.folder,
                label_of(page.source),
                chunk.heading,
                chunk.path,
                _excerpt(chunk.body, words),
            )
        )
    return PageSearch(results, matches.words_only)
