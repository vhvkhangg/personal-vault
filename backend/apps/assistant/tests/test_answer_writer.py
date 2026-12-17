from collections.abc import Callable
from threading import Event, Thread

import pytest

from apps.assistant import adapters
from apps.assistant.tests.ollama import ollama_stub


def test_writer_sends_exact_request_and_streams_text() -> None:
    from apps.assistant.adapters import Cancel, ChatMessage, OllamaWriter, WriteStats

    received: list[str] = []
    with ollama_stub() as (url, requests):
        result = OllamaWriter(url, "echo").write(
            [ChatMessage("system", "Rule"), ChatMessage("user", "Câu hỏi mèo")],
            on_text=received.append,
            cancel=Cancel(),
        )
    assert result == WriteStats(1, 1)
    assert len(received) == 3
    assert "".join(received) == "Câu hỏi mèo"
    assert requests == [
        (
            "/api/chat",
            {
                "model": "echo:latest:local",
                "messages": [
                    {"role": "system", "content": "Rule"},
                    {"role": "user", "content": "Câu hỏi mèo"},
                ],
                "stream": True,
                "think": False,
                "options": {"temperature": 0.2, "num_ctx": 12288, "num_predict": 1024},
            },
        )
    ]


@pytest.mark.parametrize("model", ["fixture:4b", "fixture:4b:LOCAL"])
def test_writer_keeps_the_original_tag_and_forces_local_execution(model: str) -> None:
    with ollama_stub() as (url, requests):
        adapters.OllamaWriter(url, model).write(
            [adapters.ChatMessage("user", "question")],
            on_text=lambda _: None,
            cancel=adapters.Cancel(),
        )
    [(endpoint, payload)] = requests
    assert endpoint == "/api/chat"
    assert isinstance(payload, dict)
    assert payload["model"] == "fixture:4b:local"


@pytest.mark.parametrize(
    ("model", "error_name", "status"),
    [
        ("missing", "AnswerModelMissing", None),
        ("server", "OllamaFailed", 500),
        ("redirect", "OllamaFailed", 307),
        ("midstream", "OllamaFailed", 0),
        ("bad_json", "OllamaFailed", 0),
        ("bad_shape", "OllamaFailed", 0),
        ("truncated", "OllamaFailed", 0),
    ],
)
def test_writer_maps_bad_responses(model: str, error_name: str, status: int | None) -> None:
    from apps.assistant.adapters import Cancel, ChatMessage, OllamaWriter

    received: list[str] = []
    with ollama_stub() as (url, requests), pytest.raises(getattr(adapters, error_name)) as raised:
        OllamaWriter(url, model).write(
            [ChatMessage("user", "question")], on_text=received.append, cancel=Cancel()
        )
    assert len(requests) == 1
    assert getattr(raised.value, "status", None) == status


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test",
        "http://localhost",
        "https://127.0.0.1",
        "http://127.0.0.1:invalid",
        "http://[::1",
    ],
)
def test_writer_refuses_unsafe_or_invalid_addresses(url: str) -> None:
    from apps.assistant.adapters import Cancel, OllamaUnavailable, OllamaWriter

    received: list[str] = []
    with pytest.raises(OllamaUnavailable):
        OllamaWriter(url, "echo").write([], on_text=received.append, cancel=Cancel())


def test_writer_abort_before_connect_is_idempotent() -> None:
    from apps.assistant.adapters import AnswerCancelled, Cancel, OllamaWriter

    cancel = Cancel()
    cancel.cancel()
    cancel.cancel()
    received: list[str] = []
    with ollama_stub() as (url, requests), pytest.raises(AnswerCancelled):
        OllamaWriter(url, "echo").write([], on_text=received.append, cancel=cancel)
    assert requests == []


@pytest.mark.parametrize("model", ["silent", "partial"])
def test_socket_shutdown_wakes_blocked_stream(model: str) -> None:
    from apps.assistant.adapters import AnswerCancelled, Cancel, ChatMessage, OllamaWriter

    ready = Event()
    got_piece = Event()
    cancel = Cancel()
    result: list[Exception] = []
    text: list[str] = []

    def on_text(piece: str) -> None:
        text.append(piece)
        got_piece.set()

    def run(call: Callable[[], object]) -> None:
        try:
            call()
        except Exception as error:
            result.append(error)

    with ollama_stub(chat_ready=ready) as (url, _):
        worker = Thread(
            target=run,
            args=(
                lambda: OllamaWriter(url, model).write(
                    [ChatMessage("user", "Question")],
                    on_text=on_text,
                    cancel=cancel,
                ),
            ),
            daemon=True,
        )
        worker.start()
        try:
            assert (got_piece if model == "partial" else ready).wait(2)
        finally:
            cancel.cancel()
            worker.join(2)
        assert not worker.is_alive()
    assert len(result) == 1
    assert isinstance(result[0], AnswerCancelled)
    assert "".join(text) == ("Text so far [1]" if model == "partial" else "")
