from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from socket import socket
from sqlite3 import Connection
from threading import Event, Thread
from uuid import UUID

import pytest
from django.db import connections
from django.test import override_settings

from apps.assistant import adapters, indexing, vectors
from apps.assistant.models import Chunk
from apps.reader.scan_hooks import ScannedText
from shared.ids import new_id

type Endpoint = tuple[str, list[tuple[str, object]]]


@pytest.fixture
def endpoint() -> Iterator[Endpoint]:
    requests: list[tuple[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            model = body["model"]
            status = {"missing": 404, "server": 500, "redirect": 307}.get(model, 200)
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/do-not-follow")
            self.end_headers()
            outputs = {
                "bad_json": b"{",
                "count": b'{"embeddings": []}',
                "ragged": b'{"embeddings": [[1], [2, 3]]}',
                "zero": b'{"embeddings": [[0, 0], [0, 0]]}',
                "strings": b'{"embeddings": [["invalid"], ["invalid"]]}',
            }
            self.wfile.write(outputs.get(model, dumps({"embeddings": [[3, 4], [3, 4]]}).encode()))

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.server_port}", requests
        server.shutdown()
        thread.join()


def test_ollama_posts_only_the_embedding_contract(endpoint: Endpoint) -> None:
    url, requests = endpoint
    adapter = adapters.OllamaEmbedder(url, "sample-model")

    assert adapter.embed(["a", "b"], timeout=10) == [[3, 4], [3, 4]]
    assert requests == [
        ("/api/embed", {"model": "sample-model", "input": ["a", "b"], "truncate": True})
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


@pytest.mark.parametrize("url", ["file:///tmp/fixture", "http://192.0.2.1", "http://example.test"])
def test_embedding_rejects_non_loopback_endpoints(url: str) -> None:
    with pytest.raises(adapters.OllamaUnavailable):
        adapters.OllamaEmbedder(url, "sample").embed(["synthetic"], timeout=0)


@pytest.fixture
def worker_connections() -> Iterator[list[Connection]]:
    handles: list[Connection] = []
    yield handles
    # Django keeps shared in-memory SQLite handles open even after close().
    # The main test connection remains open, so these worker handles can close.
    for handle in handles:
        handle.close()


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


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("error_name", "problem"),
    [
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
    ],
)
def test_only_one_thread_runs_and_clean_run_clears_error(
    monkeypatch: pytest.MonkeyPatch,
    error_name: str,
    problem: str,
    worker_connections: list[Connection],
) -> None:
    indexing.index_source("ideaverse", [ScannedText(new_id(), "Map", "text")])
    entered, release = Event(), Event()

    class Error:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            worker_connections.append(connections["default"].connection)
            entered.set()
            assert release.wait(5)
            error = getattr(adapters, error_name)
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
                worker_connections.append(connections["default"].connection)
                return [[1.0]] * len(texts)

        monkeypatch.setattr(vectors, "default_embedder", Ready)
        next_worker = vectors.start_vectors()
        assert next_worker is not None
        next_worker.join(5)
        assert vectors.vector_status() == vectors.VectorStatus(False, None)
