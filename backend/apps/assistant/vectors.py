"""Fill the local index with embeddings in small batches."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from math import hypot, isfinite
from threading import Lock, Thread
from time import perf_counter

from django.conf import settings
from django.db import close_old_connections, connection, transaction
from django.db.models import Q, QuerySet

from apps.assistant.adapters import (
    NOT_CONFIGURED as NOT_CONFIGURED,
)
from apps.assistant.adapters import (
    Embedder,
    EmbedModelMissing,
    OllamaBusy,
    OllamaError,
    OllamaFailed,
    OllamaNotConfigured,
    OllamaUnavailable,
    default_embedder,
    pack,
    unload_embed_model,
)
from apps.assistant.chunking import embed_text
from apps.assistant.models import Chunk
from apps.assistant.selectors import visible_chunks
from shared.privacy import PrivacyMode

_LOG = logging.getLogger(__name__)
_BATCH = 16
_RUN = Lock()
_STATE = Lock()
_DEFER_VECTORS = ContextVar("defer_vectors", default=False)
_problem: str | None = None
_rescan = False


@dataclass(frozen=True)
class VectorStatus:
    running: bool
    problem: str | None


def vector_status() -> VectorStatus:
    with _STATE:
        return VectorStatus(_RUN.locked(), _problem)


def _unit(vector: list[float]) -> list[float]:
    length = hypot(*vector)
    if not isfinite(length) or length == 0:
        raise OllamaFailed(0)
    return [value / length for value in vector]


def _pending(chunks: QuerySet[Chunk]) -> QuerySet[Chunk]:
    return chunks.filter(Q(vector__isnull=True) | ~Q(vector_model=settings.EMBED_MODEL))


def embed_pending(*, embedder: Embedder) -> int:
    return _embed_pending(Chunk.objects.all(), embedder=embedder)


def _embed_pending(chunks: QuerySet[Chunk], *, embedder: Embedder) -> int:
    model: str = settings.EMBED_MODEL
    pending = _pending(chunks)
    stored = 0
    while batch := list(pending.order_by("number")[:_BATCH]):
        texts = [embed_text(chunk.title, chunk.path, chunk.body) for chunk in batch]
        vectors = embedder.embed(texts, timeout=120)
        if len(vectors) != len(batch) or len({len(vector) for vector in vectors}) != 1:
            raise OllamaFailed(0)
        packed = [pack(_unit(vector)) for vector in vectors]
        with transaction.atomic():
            for chunk, vector in zip(batch, packed, strict=True):
                stored += pending.filter(pk=chunk.pk, sha256=chunk.sha256).update(
                    vector=vector, vector_model=model
                )
    return stored


@contextmanager
def defer_vectors() -> Iterator[None]:
    """Let the evaluation scan hand its work to the synchronous PUBLIC pass."""
    token = _DEFER_VECTORS.set(True)
    try:
        yield
    finally:
        _DEFER_VECTORS.reset(token)


def embed_now(*, embedder: Embedder) -> int:
    """Wait for the worker, then bring the PUBLIC index up to date synchronously."""
    global _rescan
    _RUN.acquire()
    try:
        return _embed_pending(visible_chunks(mode=PrivacyMode.PUBLIC), embedder=embedder)
    finally:
        with _STATE:
            rerun = _rescan
            _rescan = False
            _RUN.release()
        if rerun:
            # A normal scan during evaluation still needs its full background pass.
            start_vectors()


def _failure(status: int) -> str:
    return f"Ollama báo lỗi khi tính vector (mã {status}). Thử lại bằng nút “Tính vector”."


def _problem_text(error: OllamaError) -> str:
    match error:
        case OllamaNotConfigured():
            return NOT_CONFIGURED
        case OllamaBusy():
            return (
                "Ollama trả lời chậm quá khi tính vector (đang bận hoặc đang nạp model). "
                "Bấm “Tính vector” sau ít phút để tính tiếp."
            )
        case OllamaUnavailable():
            return (
                f"Không kết nối được Ollama ở {settings.OLLAMA_URL}. "
                "Mở Ollama rồi bấm “Tính vector”."
            )
        case EmbedModelMissing():
            return (
                f"Ollama chưa có model {settings.EMBED_MODEL}. Mở PowerShell, chạy: "
                f"ollama pull {settings.EMBED_MODEL}, rồi bấm “Tính vector”."
            )
        case OllamaFailed(status=status):
            return _failure(status)
        case _:
            return _failure(0)


def _worker() -> None:
    global _problem, _rescan
    count = 0
    started = perf_counter()
    try:
        close_old_connections()
        embedder = default_embedder()
        while True:
            if _pending(Chunk.objects.all()).count() > _BATCH:
                unload_embed_model()
            count += embed_pending(embedder=embedder)
            with _STATE:
                # A scan may commit just after the last empty batch was read.
                if not _rescan:
                    _problem = None
                    _RUN.release()
                    break
                _rescan = False
    except Exception as error:
        with _STATE:
            _problem = (
                _problem_text(error)
                if isinstance(error, OllamaError)
                else "Tính vector bị dừng vì lỗi trong app. Thử lại bằng nút “Tính vector”."
            )
            _rescan = False
            _RUN.release()
        _LOG.warning("Vector run failed type=%s", type(error).__name__)
    finally:
        close_old_connections()
        connection.close()
        _LOG.info("Vector run stored=%d ms=%d", count, round((perf_counter() - started) * 1000))


def start_vectors() -> Thread | None:
    global _rescan
    if settings.OLLAMA_URL is None or _DEFER_VECTORS.get():
        return None
    with _STATE:
        if not _RUN.acquire(blocking=False):
            _rescan = True
            return None
        worker = Thread(target=_worker, name="pv-vectors", daemon=True)
        try:
            worker.start()
        except RuntimeError:
            _RUN.release()
            raise
        return worker
