from collections.abc import Callable, Iterator
from hashlib import sha256
from pathlib import Path
from socket import socket
from threading import Event, Thread
from urllib.error import URLError
from uuid import UUID

import pytest
from django.test import override_settings

from apps.assistant import adapters, indexing, vectors
from apps.assistant.models import Chunk
from apps.assistant.tests.entries import STORY, entry
from apps.assistant.tests.ollama import Endpoint, ollama_stub
from apps.assistant.tests.test_retrieval import scan
from apps.reader.scan_hooks import ScannedText
from shared.ids import new_id


@pytest.fixture
def endpoint() -> Iterator[Endpoint]:
    with ollama_stub() as stub:
        yield stub


def test_ollama_posts_only_the_embedding_contract(endpoint: Endpoint) -> None:
    url, requests = endpoint
    adapter = adapters.OllamaEmbedder(url, "sample-model")

    assert adapter.embed(["a", "b"], timeout=10) == [[3, 4], [3, 4]]
    assert requests == [
        (
            "/api/embed",
            {"model": "sample-model:latest:local", "input": ["a", "b"], "truncate": True},
        )
    ]


@pytest.mark.parametrize(
    ("model", "error", "status"),
    [
        ("missing", "EmbedModelMissing", None),
        ("server", "OllamaFailed", 500),
        ("redirect", "OllamaFailed", 307),
        ("bad_json", "OllamaFailed", 0),
        ("count", "OllamaFailed", 0),
        ("ragged", "OllamaFailed", 0),
        ("zero", "OllamaFailed", 0),
        ("strings", "OllamaFailed", 0),
    ],
)
def test_ollama_reply_errors_have_safe_types(
    endpoint: Endpoint, model: str, error: str, status: int | None
) -> None:
    url, requests = endpoint

    with pytest.raises(getattr(adapters, error)) as caught:
        adapters.OllamaEmbedder(url, model).embed(["a", "b"], timeout=10)
    assert getattr(caught.value, "status", None) == status
    assert len(requests) == 1


def test_connection_refused_maps_to_unavailable() -> None:
    # Bound but not listening, so a different process cannot claim the port.
    with socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{unavailable.getsockname()[1]}"
        with pytest.raises(adapters.OllamaUnavailable):
            adapters.OllamaEmbedder(url, "sample").embed(["a"], timeout=0.5)


@pytest.mark.parametrize("error", [ConnectionRefusedError(), URLError(ConnectionRefusedError())])
def test_refused_connection_is_unavailable(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    embedder = adapters.OllamaEmbedder("http://127.0.0.1:11434", "sample")

    def refuse_connection(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(embedder._opener, "open", refuse_connection)
    with pytest.raises(adapters.OllamaUnavailable) as caught:
        embedder.embed(["synthetic"], timeout=1)
    assert type(caught.value) is adapters.OllamaUnavailable


@pytest.mark.parametrize("error", [TimeoutError(), URLError(TimeoutError())])
def test_embedding_timeout_is_busy(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    embedder = adapters.OllamaEmbedder("http://127.0.0.1:11434", "sample")

    def timed_out(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(embedder._opener, "open", timed_out)
    with pytest.raises(adapters.OllamaBusy):
        embedder.embed(["synthetic"], timeout=1)


@pytest.mark.parametrize("url", ["file:///tmp/fixture", "http://192.0.2.1", "http://example.test"])
def test_embedding_rejects_non_loopback_endpoints(url: str) -> None:
    with pytest.raises(adapters.OllamaUnavailable):
        adapters.OllamaEmbedder(url, "sample").embed(["synthetic"], timeout=0)


@pytest.mark.django_db
def test_embedding_batches_in_number_order_and_replaces_only_missing_or_old_model() -> None:
    page: UUID = new_id()
    indexing.index_source(
        "ideaverse",
        [ScannedText(page, "Map", "\n".join(f"# H{i}\nabcd {i}" for i in range(20)))],
    )
    current = Chunk.objects.get(number=2)
    old = Chunk.objects.get(number=17)
    Chunk.objects.filter(pk=current.pk).update(vector=adapters.pack([1, 0]), vector_model="bge-m3")
    Chunk.objects.filter(pk=old.pk).update(vector=adapters.pack([1, 0]), vector_model="old")
    sent: list[str] = []
    batches: list[int] = []

    class Embed:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            assert timeout == 120
            sent.extend(texts)
            batches.append(len(texts))
            return [[3.0, 4.0]] * len(texts)

    assert vectors.embed_pending(embedder=Embed()) == 19
    assert batches == [16, 3]
    assert [int(text.split()[-1]) for text in sent] == [0, *range(2, 20)]
    current.refresh_from_db()
    old.refresh_from_db()
    assert current.vector is not None
    assert old.vector is not None
    assert list(adapters.unpack(current.vector)) == [1, 0]
    assert list(adapters.unpack(old.vector)) == pytest.approx([0.6, 0.8])
    assert old.vector_model == "bge-m3"


@pytest.mark.django_db
def test_empty_heading_chunk_hash_matches_the_text_sent_to_ollama() -> None:
    indexing.index_source("ideaverse", [ScannedText(new_id(), "Map", "#\n\nbody")])
    sent: list[str] = []

    class RecordingEmbedder:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            sent.extend(texts)
            return [[1.0]]

    assert vectors.embed_pending(embedder=RecordingEmbedder()) == 1
    assert sent == ["Map\n\nbody"]
    chunk = Chunk.objects.get()
    assert (chunk.heading, chunk.path, chunk.sha256) == (
        1,
        "",
        sha256(sent[0].encode("utf-8")).hexdigest(),
    )


@pytest.mark.django_db
def test_vector_reply_for_changed_sha_is_discarded() -> None:
    page = new_id()
    indexing.index_source("ideaverse", [ScannedText(page, "Map", "old")])

    class Embed:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            if "old" in texts[0]:
                indexing.index_source("ideaverse", [ScannedText(page, "Map", "new")])
            else:
                assert Chunk.objects.get().vector is None
            return [[1.0, 0.0]]

    assert vectors.embed_pending(embedder=Embed()) == 1
    assert Chunk.objects.get().body == "new"


@pytest.mark.usefixtures("vector_worker_db")
def test_embed_now_waits_for_the_running_pass_then_embeds_pending(tmp_path: Path) -> None:
    pages = scan(tmp_path, {"CORE/Map.md": "text"})
    entered, finished = Event(), Event()
    counts: list[int] = []

    class Embed:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            return [[1.0]] * len(texts)

    def run() -> None:
        entered.set()
        counts.append(vectors.embed_now(embedder=Embed()))
        finished.set()

    # Use the same lock as the worker without racing for a SQLite write.
    with vectors._RUN:
        waiter = Thread(target=run, name="pv-vectors")
        waiter.start()
        assert entered.wait(5)
        assert not finished.wait(0.1)

    waiter.join(5)
    assert counts == [1]
    assert Chunk.objects.get(page_id=pages["Map"].pk).vector is not None


def test_scan_during_embed_now_does_not_lose_the_new_pass(
    tmp_path: Path, vector_worker_db: Callable[[], None]
) -> None:
    scan(tmp_path, {"CORE/Map.md": "first"})
    with ollama_stub() as (url, _), override_settings(OLLAMA_URL=url):

        class Embed:
            def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
                if texts[0].endswith("first"):
                    scan(tmp_path, {"CORE/Map.md": "second"})
                    entry(STORY, "CANARY-PRIVATE unprocessed", nsfw=True)
                return [[1.0]] * len(texts)

        assert vectors.embed_now(embedder=Embed()) == 1
        vector_worker_db()
        assert Chunk.objects.get(body="second").vector is not None
        assert Chunk.objects.get(title="CANARY-PRIVATE unprocessed").vector is not None


@pytest.mark.usefixtures("vector_worker_db")
@pytest.mark.parametrize(
    ("error_name", "problem"),
    [
        (
            "OllamaBusy",
            "Ollama trả lời chậm quá khi tính vector (đang bận hoặc đang nạp model). "
            "Bấm “Tính vector” sau ít phút để tính tiếp.",
        ),
        (
            "OllamaUnavailable",
            "Không kết nối được Ollama ở http://127.0.0.1:11434. Mở Ollama rồi bấm “Tính vector”.",
        ),
        (
            "EmbedModelMissing",
            "Ollama chưa có model bge-m3. Mở PowerShell, chạy: ollama pull bge-m3, "
            "rồi bấm “Tính vector”.",
        ),
        (
            "OllamaFailed",
            "Ollama báo lỗi khi tính vector (mã 500). Thử lại bằng nút “Tính vector”.",
        ),
        ("OllamaNotConfigured", "Chưa đặt Ollama cho app này."),
        (
            "RuntimeError",
            "Tính vector bị dừng vì lỗi trong app. Thử lại bằng nút “Tính vector”.",
        ),
    ],
)
def test_only_one_thread_runs_and_clean_run_clears_error(
    monkeypatch: pytest.MonkeyPatch,
    error_name: str,
    problem: str,
) -> None:
    indexing.index_source("ideaverse", [ScannedText(new_id(), "Map", "text")])
    entered, release = Event(), Event()

    class Error:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            entered.set()
            assert release.wait(5)
            error = RuntimeError if error_name == "RuntimeError" else getattr(adapters, error_name)
            raise error(500) if error_name == "OllamaFailed" else error()

    assert vectors.start_vectors() is None
    with override_settings(OLLAMA_URL="http://127.0.0.1:11434"):
        monkeypatch.setattr(vectors, "default_embedder", Error)
        worker = vectors.start_vectors()
        assert worker is not None
        assert worker.daemon
        assert worker.name == "pv-vectors"
        try:
            assert entered.wait(5)
            assert vectors.vector_status().running
            assert vectors.start_vectors() is None
        finally:
            release.set()
            worker.join(5)
        assert not vectors.vector_status().running
        assert vectors.vector_status().problem == problem

        class Ready:
            def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
                return [[1.0]] * len(texts)

        monkeypatch.setattr(vectors, "default_embedder", Ready)
        next_worker = vectors.start_vectors()
        assert next_worker is not None
        next_worker.join(5)
        assert vectors.vector_status() == vectors.VectorStatus(False, None)
