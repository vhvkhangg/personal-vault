from collections.abc import Callable, Iterator
from contextlib import closing
from email.message import Message
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
from json import loads
from pathlib import Path
from socket import socket
from sqlite3 import connect
from threading import Event, Thread
from typing import NoReturn
from urllib.error import HTTPError, URLError
from urllib.request import Request
from uuid import UUID

import pytest
from django.db import connection, transaction
from django.test import override_settings

from apps.assistant import adapters, indexing, vectors
from apps.assistant.models import Chunk
from apps.assistant.tests.entries import (
    NOW,
    PRIVATE,
    STORY,
    entry,
    leftover_chunk,
    receive_mark,
)
from apps.assistant.tests.ollama import Endpoint, ollama_stub
from apps.assistant.tests.test_retrieval import scan
from apps.reader.models import Page
from apps.reader.scan_hooks import ScannedText
from apps.sync import adapters as sync_adapters
from apps.vault.services import set_nsfw


def _page(title: str) -> UUID:
    """The page a chunk belongs to: the index leaves out chunks of a page that is gone."""
    return Page.objects.create(
        source="ideaverse",
        path=f"{title}.md",
        title=title,
        position=1,
        size=1,
        modified_at=NOW,
        scanned_at=NOW,
    ).pk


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


def test_ollama_embedder_sends_options_when_configured(endpoint: Endpoint) -> None:
    url, requests = endpoint
    adapter = adapters.OllamaEmbedder(url, "sample-model", options={"num_gpu": 0})

    assert adapter.embed(["a"], timeout=10) == [[3, 4]]
    assert requests == [
        (
            "/api/embed",
            {
                "model": "sample-model:latest:local",
                "input": ["a"],
                "truncate": True,
                "options": {"num_gpu": 0},
            },
        )
    ]


class _FakeResponse:
    def __init__(self, body: bytes = b'{"embeddings": [[3.0, 4.0]]}', *, status: int = 200) -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class RecordingOpener:
    def __init__(
        self, response: _FakeResponse | None = None, *, error: Exception | None = None
    ) -> None:
        self.requests: list[tuple[str, str, dict[str, object], float]] = []
        self._response = _FakeResponse() if response is None else response
        self._error = error

    @property
    def bodies(self) -> list[dict[str, object]]:
        return [body for _, _, body, _ in self.requests]

    def open(self, request: Request, *, timeout: float) -> _FakeResponse:
        assert isinstance(request.data, bytes)
        self.requests.append((request.full_url, request.get_method(), loads(request.data), timeout))
        if self._error is not None:
            raise self._error
        return self._response


def test_embedder_request_body_omits_or_includes_options() -> None:
    opener = RecordingOpener(_FakeResponse(b'{"embeddings": [[3.0, 4.0], [3.0, 4.0]]}'))
    adapters.OllamaEmbedder("http://127.0.0.1:11434", "sample-model", opener=opener).embed(
        ["a", "b"], timeout=10
    )
    single_opener = RecordingOpener()
    adapters.OllamaEmbedder(
        "http://127.0.0.1:11434", "sample-model", options={"num_gpu": 0}, opener=single_opener
    ).embed(["a"], timeout=10)

    assert opener.bodies + single_opener.bodies == [
        {"model": "sample-model:latest:local", "input": ["a", "b"], "truncate": True},
        {
            "model": "sample-model:latest:local",
            "input": ["a"],
            "truncate": True,
            "options": {"num_gpu": 0},
        },
    ]


def test_unload_sends_exact_body_without_options_or_truncate() -> None:
    opener = RecordingOpener(_FakeResponse(b'{"embeddings": []}'))
    embedder = adapters.OllamaEmbedder(
        "http://127.0.0.1:11434", "sample-model", options={"num_gpu": 0}, opener=opener
    )

    embedder.unload(timeout=10)

    assert opener.requests == [
        (
            "http://127.0.0.1:11434/api/embed",
            "POST",
            {"model": "sample-model:latest:local", "input": [], "keep_alive": 0},
            10,
        )
    ]


@pytest.mark.parametrize(
    ("error", "response", "expected", "status"),
    [
        (
            HTTPError("http://127.0.0.1:11434/api/embed", 404, "Not Found", Message(), BytesIO()),
            None,
            "EmbedModelMissing",
            None,
        ),
        (
            HTTPError(
                "http://127.0.0.1:11434/api/embed", 500, "Server Error", Message(), BytesIO()
            ),
            None,
            "OllamaFailed",
            500,
        ),
        (None, _FakeResponse(b"", status=307), "OllamaFailed", 307),
        (TimeoutError(), None, "OllamaBusy", None),
        (URLError(TimeoutError()), None, "OllamaBusy", None),
        (ConnectionRefusedError(), None, "OllamaUnavailable", None),
        (URLError(ConnectionRefusedError()), None, "OllamaUnavailable", None),
        (HTTPException("bad reply"), None, "OllamaFailed", 0),
    ],
)
def test_unload_maps_errors_like_embed(
    error: Exception | None,
    response: _FakeResponse | None,
    expected: str,
    status: int | None,
) -> None:
    opener = RecordingOpener(response, error=error)
    embedder = adapters.OllamaEmbedder("http://127.0.0.1:11434", "sample-model", opener=opener)

    with pytest.raises(getattr(adapters, expected)) as caught:
        embedder.unload(timeout=10)

    assert type(caught.value) is getattr(adapters, expected)
    assert getattr(caught.value, "status", None) == status
    assert len(opener.requests) == 1


def test_unload_rejects_non_loopback_and_helper_skips_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(adapters.OllamaUnavailable):
        adapters.OllamaEmbedder("http://example.test", "sample-model").unload(timeout=10)

    with override_settings(OLLAMA_URL=None), monkeypatch.context() as patch:
        patch.setattr(
            adapters,
            "OllamaEmbedder",
            lambda *args, **kwargs: pytest.fail("unload_embed_model must not run without URL"),
        )
        adapters.unload_embed_model()

    with (
        override_settings(OLLAMA_URL="http://example.test"),
        pytest.raises(adapters.OllamaUnavailable),
    ):
        adapters.unload_embed_model()


def test_query_embedder_uses_cpu_and_unconfigured_without_url() -> None:
    with override_settings(OLLAMA_URL=None):
        assert isinstance(adapters.default_embedder(), adapters.UnconfiguredEmbedder)
        assert isinstance(adapters.query_embedder(), adapters.UnconfiguredEmbedder)
    with override_settings(OLLAMA_URL="http://127.0.0.1:11434", EMBED_MODEL="bge-m3"):
        default = adapters.default_embedder()
        query = adapters.query_embedder()
        assert isinstance(default, adapters.OllamaEmbedder)
        assert isinstance(query, adapters.OllamaEmbedder)
        assert default.options is None
        assert query.options == {"num_gpu": 0}


@pytest.mark.django_db
def test_embed_now_with_default_embedder_sends_no_options(
    tmp_path: Path, endpoint: Endpoint
) -> None:
    scan(tmp_path, {"CORE/Map.md": "text"})
    url, requests = endpoint
    with override_settings(OLLAMA_URL=url):
        assert vectors.embed_now(embedder=adapters.default_embedder()) == 1

    assert len(requests) == 1
    path, body = requests[0]
    assert path == "/api/embed"
    assert isinstance(body, dict)
    assert "options" not in body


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


class FailingOpener:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def open(self, request: Request, *, timeout: float) -> NoReturn:
        raise self.error


@pytest.mark.parametrize("error", [ConnectionRefusedError(), URLError(ConnectionRefusedError())])
def test_refused_connection_is_unavailable(error: Exception) -> None:
    embedder = adapters.OllamaEmbedder(
        "http://127.0.0.1:11434", "sample", opener=FailingOpener(error)
    )
    with pytest.raises(adapters.OllamaUnavailable) as caught:
        embedder.embed(["synthetic"], timeout=1)
    assert type(caught.value) is adapters.OllamaUnavailable


@pytest.mark.parametrize("error", [TimeoutError(), URLError(TimeoutError())])
def test_embedding_timeout_is_busy(error: Exception) -> None:
    embedder = adapters.OllamaEmbedder(
        "http://127.0.0.1:11434", "sample", opener=FailingOpener(error)
    )
    with pytest.raises(adapters.OllamaBusy):
        embedder.embed(["synthetic"], timeout=1)


@pytest.mark.parametrize("url", ["file:///tmp/fixture", "http://192.0.2.1", "http://example.test"])
def test_embedding_rejects_non_loopback_endpoints(url: str) -> None:
    with pytest.raises(adapters.OllamaUnavailable):
        adapters.OllamaEmbedder(url, "sample").embed(["synthetic"], timeout=0)


@pytest.mark.django_db
def test_embedding_batches_in_number_order_and_replaces_only_missing_or_old_model() -> None:
    page = _page("Map")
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
    indexing.index_source("ideaverse", [ScannedText(_page("Map"), "Map", "#\n\nbody")])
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
    page = _page("Map")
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
    tmp_path: Path, vector_worker_db: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    scan(tmp_path, {"CORE/Map.md": "first"})
    real_embed_pending = vectors.embed_pending
    scanned = False

    def embed_pending_then_scan(*, embedder: adapters.Embedder) -> int:
        """The scan commits after the last empty batch was read: only a new pass sees it."""
        nonlocal scanned
        stored = real_embed_pending(embedder=embedder)
        if not scanned:
            scanned = True
            scan(tmp_path, {"CORE/Map.md": "second"})
        return stored

    class Embed:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            assert not texts[0].endswith("second")
            return [[1.0]] * len(texts)

    monkeypatch.setattr(vectors, "embed_pending", embed_pending_then_scan)
    with ollama_stub() as (url, _), override_settings(OLLAMA_URL=url):
        assert vectors.embed_now(embedder=Embed()) == 1
        vector_worker_db()
        assert Chunk.objects.get(body="second").vector is not None


@pytest.mark.django_db
def test_vectors_never_send_an_nsfw_entry_to_the_model() -> None:
    entry(STORY, "Cloud Sword")
    marked = entry(STORY, "CANARY-PRIVATE marked")
    set_nsfw(marked.pk, mode=PRIVATE, nsfw=True, now=NOW)
    leftover = leftover_chunk(marked, "CANARY-PRIVATE leftover")
    sent: list[str] = []

    class Embed:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            sent.extend(texts)
            return [[1.0]] * len(texts)

    assert vectors.embed_pending(embedder=Embed()) == 1
    assert "Cloud Sword" in sent[0]
    assert "CANARY-PRIVATE" not in "".join(sent)
    leftover.refresh_from_db()
    assert leftover.vector is None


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
    indexing.index_source("ideaverse", [ScannedText(_page("Map"), "Map", "text")])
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


def test_a_restore_into_a_copy_starts_no_worker_and_an_ordinary_apply_does(
    monkeypatch: pytest.MonkeyPatch, vector_worker_db: Callable[[], None], tmp_path: Path
) -> None:
    """The worker's own connection would be the live database, not the copy."""
    runs: list[int] = []

    class Ready:
        def __init__(self) -> None:
            runs.append(1)

        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            return [[1.0]] * len(texts)

    monkeypatch.setattr(vectors, "default_embedder", Ready)
    story = entry(STORY, "Truyện CANARY-PRIVATE", nsfw=True)
    connection.ensure_connection()
    assert connection.connection is not None
    copy = tmp_path / "copy.sqlite3"
    with closing(connect(copy)) as out:
        connection.connection.backup(out)

    with override_settings(OLLAMA_URL="http://127.0.0.1:11434"):
        with sync_adapters.restore_connection(copy), transaction.atomic():
            receive_mark(story, nsfw=False)
            assert Chunk.objects.exists()
        vector_worker_db()
        assert runs == []

        with transaction.atomic():
            receive_mark(story, nsfw=False)
        vector_worker_db()
        assert runs == [1]


@pytest.mark.usefixtures("vector_worker_db")
@pytest.mark.parametrize(
    ("waiting", "expected_events"),
    [
        (0, []),
        (16, [("embed", 16)]),
        (17, ["unload", ("embed", 16), ("embed", 1)]),
    ],
)
def test_worker_unloads_only_when_more_than_one_batch_waits(
    monkeypatch: pytest.MonkeyPatch,
    waiting: int,
    expected_events: list[object],
) -> None:
    if waiting:
        indexing.index_source(
            "ideaverse",
            [
                ScannedText(
                    _page("Map"), "Map", "\n".join(f"# H{i}\nbody {i}" for i in range(waiting))
                )
            ],
        )
    events: list[object] = []

    class RecordingEmbedder:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            events.append(("embed", len(texts)))
            return [[1.0]] * len(texts)

    def record_unload(*, timeout: float = 10) -> None:
        events.append("unload")

    with override_settings(OLLAMA_URL="http://127.0.0.1:11434"):
        monkeypatch.setattr(vectors, "default_embedder", RecordingEmbedder)
        monkeypatch.setattr(vectors, "unload_embed_model", record_unload)
        worker = vectors.start_vectors()
        assert worker is not None
        worker.join(5)

    assert events == expected_events
    assert vectors.vector_status() == vectors.VectorStatus(False, None)


@pytest.mark.usefixtures("vector_worker_db")
def test_worker_unloads_again_when_rescan_finds_more_than_one_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    indexing.index_source(
        "ideaverse",
        [ScannedText(_page("Map"), "Map", "\n".join(f"# H{i}\nbody {i}" for i in range(17)))],
    )
    events: list[object] = []
    real_embed_pending = vectors.embed_pending
    rescanned = False

    class RecordingEmbedder:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            events.append(("embed", len(texts)))
            return [[1.0]] * len(texts)

    def record_unload(*, timeout: float = 10) -> None:
        events.append("unload")

    def embed_pending_with_rescan(*, embedder: adapters.Embedder) -> int:
        nonlocal rescanned
        stored = real_embed_pending(embedder=embedder)
        if not rescanned:
            rescanned = True
            indexing.index_source(
                "ideaverse",
                [
                    ScannedText(
                        _page("Rescan"), "Rescan", "\n".join(f"# R{i}\nbody {i}" for i in range(17))
                    )
                ],
            )
        return stored

    with override_settings(OLLAMA_URL="http://127.0.0.1:11434"):
        monkeypatch.setattr(vectors, "default_embedder", RecordingEmbedder)
        monkeypatch.setattr(vectors, "unload_embed_model", record_unload)
        monkeypatch.setattr(vectors, "embed_pending", embed_pending_with_rescan)
        worker = vectors.start_vectors()
        assert worker is not None
        worker.join(5)

    assert events == [
        "unload",
        ("embed", 16),
        ("embed", 1),
        "unload",
        ("embed", 16),
        ("embed", 1),
    ]
    assert vectors.vector_status() == vectors.VectorStatus(False, None)
    assert not Chunk.objects.filter(vector__isnull=True).exists()


@pytest.mark.usefixtures("vector_worker_db")
@pytest.mark.parametrize(
    ("error", "problem"),
    [
        (
            adapters.OllamaUnavailable(),
            "Không kết nối được Ollama ở http://127.0.0.1:11434. Mở Ollama rồi bấm “Tính vector”.",
        ),
        (
            adapters.OllamaBusy(),
            "Ollama trả lời chậm quá khi tính vector (đang bận hoặc đang nạp model). "
            "Bấm “Tính vector” sau ít phút để tính tiếp.",
        ),
        (
            adapters.EmbedModelMissing(),
            "Ollama chưa có model bge-m3. Mở PowerShell, chạy: ollama pull bge-m3, "
            "rồi bấm “Tính vector”.",
        ),
        (
            adapters.OllamaFailed(500),
            "Ollama báo lỗi khi tính vector (mã 500). Thử lại bằng nút “Tính vector”.",
        ),
    ],
)
def test_worker_unload_failure_sets_problem_and_releases_run(
    monkeypatch: pytest.MonkeyPatch,
    error: adapters.OllamaError,
    problem: str,
) -> None:
    indexing.index_source(
        "ideaverse",
        [ScannedText(_page("Map"), "Map", "\n".join(f"# H{i}\nbody {i}" for i in range(17)))],
    )

    class NeverEmbed:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            pytest.fail("embed must not run after unload fails")

    def fail_unload(*, timeout: float = 10) -> None:
        raise error

    with override_settings(OLLAMA_URL="http://127.0.0.1:11434"):
        monkeypatch.setattr(vectors, "default_embedder", NeverEmbed)
        monkeypatch.setattr(vectors, "unload_embed_model", fail_unload)
        worker = vectors.start_vectors()
        assert worker is not None
        worker.join(5)
        assert vectors.vector_status() == vectors.VectorStatus(False, problem)

        # The run lock is released so a follow-up pass can start cleanly.
        class Ready:
            def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
                return [[1.0]] * len(texts)

        monkeypatch.setattr(vectors, "default_embedder", Ready)
        monkeypatch.setattr(vectors, "unload_embed_model", lambda *, timeout=10: None)
        next_worker = vectors.start_vectors()
        assert next_worker is not None
        next_worker.join(5)
        assert vectors.vector_status() == vectors.VectorStatus(False, None)
