from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from threading import Event
from threading import enumerate as running_threads
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from django.test import Client, override_settings
from pytest_django.fixtures import Settings

from apps.assistant import adapters
from apps.assistant.retrieval import NO_LIMITS, Gathered, SourceLimits, gather_sources
from apps.assistant.selectors import SearchScope
from apps.assistant.tests.entries import (
    KINDS,
    NOW,
    PRIVATE,
    STORY,
    entry,
    leftover_chunk,
    receive_mark,
)
from apps.assistant.tests.ollama import ollama_stub
from apps.assistant.tests.test_retrieval import scan
from apps.vault import services
from apps.vault.models import Entry
from tests.helpers import make_owner_client, unlock

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse

API = "/api/assistant/answers"
pytestmark = pytest.mark.django_db


def ask(client: Client, question: str, **extra: object) -> _MonkeyPatchedWSGIResponse:
    return client.post(API, {"question": question, **extra}, content_type="application/json")


def test_job_transitions_busy_and_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    story = entry(STORY, "Quartz", review="Quartz is blue.")
    job = answers.start_answer("Quartz", scope=SearchScope.FICTION, page_id=None)
    assert job.state == answers.AnswerState.SEARCHING
    assert job.state_text == "Đang tìm nguồn… Đã chạy 0 giây."
    with pytest.raises(answers.AnswerBusy):
        answers.start_answer("Other", scope=SearchScope.ALL, page_id=None)

    class Writer:
        def write(
            self,
            messages: list[adapters.ChatMessage],
            *,
            on_text: Callable[[str], None],
            cancel: adapters.Cancel,
        ) -> adapters.WriteStats:
            current = answers.get_answer(job.id)
            assert current.state == answers.AnswerState.WRITING
            assert current.state_text.startswith("Đang chờ Ollama đọc 2 nguồn")
            on_text("Quartz [1]")
            assert answers.get_answer(job.id).state_text.startswith("Đang viết câu trả lời…")
            return adapters.WriteStats(41, 5)

    answers.run_answer(job, embedder=adapters.UnconfiguredEmbedder(), writer=Writer())
    final = answers.get_answer(job.id)
    assert final.state == answers.AnswerState.DONE
    assert final.state_text == "Xong sau 0 giây."
    assert replace(final, finished=final.created + timedelta(seconds=160)).state_text == (
        "Xong sau 2 phút 40 giây."
    )
    assert final.text == "Quartz [1]"
    assert final.sources[0].id == story.pk
    assert answers.stop_answer(job.id) == final


@pytest.mark.parametrize("has_page", [False, True])
def test_job_identifies_the_page_to_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_page: bool
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    pages = scan(tmp_path, {"CORE/Mây.md": "# Ghi chú\nMây ở trên núi."})
    question = "Nhân vật này ở đâu?" if has_page else "Mây ở đâu?"
    job = answers.start_answer(
        question, scope=SearchScope.ALL, page_id=pages["Mây"].pk if has_page else None
    )

    with ollama_stub() as (url, requests), override_settings(OLLAMA_URL=url, ANSWER_MODEL="cite"):
        answers.run_answer(
            job, embedder=adapters.UnconfiguredEmbedder(), writer=adapters.default_writer()
        )

    assert answers.get_answer(job.id).state is answers.AnswerState.DONE
    [chat] = [body for endpoint, body in requests if endpoint == "/api/chat"]
    assert isinstance(chat, dict)
    user = next(message["content"] for message in chat["messages"] if message["role"] == "user")
    if has_page:
        assert user.endswith(f"Trang đang hỏi: Mây\n\nCâu hỏi: {question}")
    else:
        assert "Trang đang hỏi:" not in user


@pytest.mark.parametrize(
    ("error", "problem"),
    [
        (None, "Ollama không viết gì. Hỏi lại sau."),
        ("OllamaNotConfigured", "Chưa đặt Ollama cho app này."),
        (
            "OllamaBusy",
            "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Hỏi lại sau ít phút.",
        ),
        (
            "OllamaUnavailable",
            "Không kết nối được Ollama ở http://127.0.0.1:11434. Mở Ollama rồi hỏi lại.",
        ),
        (
            "AnswerModelMissing",
            "Ollama chưa có model qwen3.5:4b. Mở PowerShell, chạy: "
            "ollama pull qwen3.5:4b, rồi hỏi lại.",
        ),
        ("OllamaFailed", "Ollama báo lỗi khi viết câu trả lời (mã 500). Hỏi lại sau."),
        ("AnswerCancelled", "Ollama báo lỗi khi viết câu trả lời (mã 0). Hỏi lại sau."),
        ("app", "Trả lời bị dừng vì lỗi trong app. Hỏi lại sau."),
    ],
)
def test_failed_job_keeps_sources_and_uses_fixed_problem(
    error: str | None,
    problem: str,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    settings.OLLAMA_URL = "http://127.0.0.1:11434"
    # Not NSFW, or the model would never read it; the logs may hold no title or content.
    story = entry(STORY, "Quartz", review="CANARY-PRIVATE")

    class Writer:
        def write(
            self,
            messages: list[adapters.ChatMessage],
            *,
            on_text: Callable[[str], None],
            cancel: adapters.Cancel,
        ) -> adapters.WriteStats:
            assert any("CANARY-PRIVATE" in item.content for item in messages)
            if error == "app":
                raise ValueError("CANARY-PRIVATE")
            if error == "OllamaFailed":
                raise adapters.OllamaFailed(500)
            if error:
                raise getattr(adapters, error)
            on_text("<think>CANARY-PRIVATE</think> [99]")
            return adapters.WriteStats(3, 1)

    job = answers.start_answer("Quartz CANARY-PRIVATE", scope=SearchScope.ALL, page_id=None)
    answers.run_answer(job, embedder=adapters.UnconfiguredEmbedder(), writer=Writer())
    final = answers.get_answer(job.id)
    assert final.state == answers.AnswerState.FAILED
    assert final.problem == final.state_text == problem
    assert final.sources[0].id == story.pk
    assert "CANARY-PRIVATE" not in caplog.text


def test_no_sources_skips_writer_and_limits_history_to_twenty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})

    class Writer:
        def write(
            self,
            messages: list[adapters.ChatMessage],
            *,
            on_text: Callable[[str], None],
            cancel: adapters.Cancel,
        ) -> adapters.WriteStats:
            pytest.fail("No source should call the writer")

    monkeypatch.setattr(
        answers,
        "_spawn",
        lambda job: answers.run_answer(
            job,
            embedder=adapters.UnconfiguredEmbedder(),
            writer=Writer(),
        ),
    )
    jobs = [
        answers.start_answer(f"Question {n}", scope=SearchScope.FICTION, page_id=None)
        for n in range(21)
    ]
    assert jobs[0].state == answers.AnswerState.NO_SOURCES
    assert (
        jobs[0].state_text
        == "Không tìm thấy nguồn nào cho câu hỏi này. Thử hỏi cách khác hoặc chọn “Tất cả”."
    )
    assert [job.id for job in answers.recent_answers()] == [job.id for job in jobs[20:0:-1]]
    with pytest.raises(answers.AnswerNotFound):
        answers.get_answer(jobs[0].id)


@pytest.mark.parametrize(
    ("timeout", "model", "state"),
    [
        (False, "silent", "stopped"),
        (True, "silent", "timed_out"),
        (False, "partial", "stopped"),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_real_worker_shuts_down_socket_within_two_seconds(
    timeout: bool,
    model: str,
    state: str,
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    answer_worker_db: Callable[[], None],
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    if timeout:
        monkeypatch.setattr(answers, "_ANSWER_LIMIT", 1.5)
    entry(STORY, "Quartz", review="Study Quartz")
    ready = Event()
    with ollama_stub(chat_ready=ready) as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, model
        job = answers.start_answer("Quartz", scope=SearchScope.ALL, page_id=None)
        worker = next(thread for thread in running_threads() if thread.name == "pv-answer")
        try:
            assert ready.wait(2)
            if model == "partial":
                # The adapter test separately verifies the real socket can return this piece.
                for _ in range(100):
                    if answers.get_answer(job.id).text:
                        break
                    Event().wait(0.01)
            if not timeout:
                answers.stop_answer(job.id)
            worker.join(2)
            assert not worker.is_alive()
            finished = answers.get_answer(job.id)
            assert finished.state == state
            assert finished.text == ("Text so far [1]" if model == "partial" else "")
            assert finished.sources
        finally:
            answers.stop_answer(job.id)
            worker.join(2)


def test_api_job_contract_and_openapi(inline_answers: None, settings: Settings) -> None:
    entry(STORY, "Quartz", review="Quartz is blue.")
    owner = make_owner_client()
    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "cite"
        response = ask(owner, "Quartz", scope=STORY)
    assert response.status_code == 202
    data = response.json()
    route = f"{API}/{data['id']}"
    assert data["question"] == "Quartz"
    assert data["scope"] == STORY
    assert data["page_id"] is None
    assert data["state"] == "done"
    assert data["text"] == "<b>Answer</b> [1]\nAnother [1]."
    assert data["citations"][0]["number"] == 1
    assert data["citations"][0]["cited"] is True
    assert data["citations"][1]["cited"] is False
    assert "body" not in data["citations"][0]
    assert data["elapsed_seconds"] >= 0
    assert "Xong sau" in data["state_text"]
    assert owner.get(route, headers={"X-PV-Passive": "1"}).json() == data
    assert owner.post(f"{route}/stop").json() == data
    [summary] = owner.get(API).json()
    assert set(summary) == {"id", "question", "state", "created"}
    assert summary["id"] == data["id"]
    assert "no-store" in response.headers["Cache-Control"]
    schemas = owner.get("/api/openapi.json").json()["components"]["schemas"]
    assert {"AnswerAskIn", "AnswerOut", "AnswerSourceOut", "AnswerListOut"} <= schemas.keys()


@pytest.mark.parametrize(
    ("question", "detail"),
    [
        ("", "Gõ câu hỏi."),
        ("!!!", "Gõ câu hỏi."),
        ("🪨", "Gõ câu hỏi."),
        ("a" * 501, "Gõ ngắn hơn (tối đa 500 ký tự)."),
    ],
    ids=["empty", "punctuation", "emoji", "too-long"],
)
def test_api_invalid_question_has_fixed_422(question: str, detail: str) -> None:
    response = ask(make_owner_client(), question)
    assert response.status_code == 422
    assert response.json() == {"detail": detail}


def test_api_normalizes_question_before_validation_storage_and_prompt(
    inline_answers: None, settings: Settings
) -> None:
    entry(STORY, "Quartz", review="Quartz is blue.")
    owner = make_owner_client()
    question = "Quartz " + "a\u0306" * 493
    expected = "Quartz " + "ă" * 493
    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "echo"
        response = ask(owner, question)

    assert response.status_code == 202
    created = response.json()
    assert created["question"] == expected
    assert created["text"].endswith(f"\n\nCâu hỏi: {expected}")
    assert owner.get(API).json()[0]["question"] == expected


def test_api_busy_and_unknown_page(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    owner = make_owner_client()
    assert (
        ask(owner, "Question?", page_id="00000000-0000-0000-0000-000000000000").status_code == 404
    )
    assert ask(owner, "1").status_code == 202
    unlock(owner)
    response = ask(owner, "Second question")
    assert response.status_code == 409
    assert response.json() == {
        "detail": "Trợ lý đang trả lời một câu hỏi khác. "
        "Chờ xong hoặc bấm “Dừng” ở câu đó rồi hỏi lại."
    }


@pytest.mark.parametrize("pin", [False, True])
@pytest.mark.parametrize(
    "change", ["mark entry", "receive the mark", "trash entry", "drop page", "remove tag"]
)
def test_api_job_visibility_is_checked_again_for_detail_stop_and_history(
    change: str, pin: bool, inline_answers: None, tmp_path: Path
) -> None:
    story = entry(STORY, "Quartz", review="Quartz is blue.")
    owner = make_owner_client()
    if pin:
        unlock(owner)
    if change == "drop page":
        scan(tmp_path, {"CORE/Quartz.md": "Quartz is blue."})
    if change == "remove tag":
        group = services.create_group(mode=PRIVATE, name="Synthetic tag group")
        tag = services.create_tag(group.pk, mode=PRIVATE, name="Quartz")
        services.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    created = ask(owner, "Quartz").json()
    assert created["citations"]
    if change == "drop page":
        (tmp_path / "CORE/Quartz.md").unlink()
        scan(tmp_path, {})
    elif change == "mark entry":
        services.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=NOW + timedelta(seconds=1))
    elif change == "receive the mark":
        receive_mark(story, nsfw=True)
    elif change == "trash entry":
        services.trash_entry(story.pk, mode=PRIVATE, now=NOW + timedelta(seconds=1))
    elif change == "remove tag":
        assert created["tags"] == ["Quartz"]
        services.untag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW + timedelta(seconds=1))
    route = f"{API}/{created['id']}"
    missing = owner.get(f"{API}/00000000-0000-0000-0000-000000000000")
    for response in (owner.get(route), owner.post(f"{route}/stop")):
        assert response.status_code == 404
        assert response.json() == missing.json()
    assert owner.get(API).json() == []


def _hide(story: Entry, change: str) -> None:
    later = NOW + timedelta(seconds=1)
    if change == "mark":
        services.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=later)
    else:
        services.trash_entry(story.pk, mode=PRIVATE, now=later)


@pytest.mark.parametrize("change", ["mark", "trash"])
@pytest.mark.parametrize("first_look", ["detail", "stop", "history", "new question"])
def test_a_running_answer_ends_when_its_source_is_hidden(
    first_look: str, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    story = entry(STORY, "Quartz", review="Quartz is blue.")
    job = answers.start_answer("Quartz", scope=SearchScope.ALL, page_id=None)
    written: list[str] = []

    class Writer:
        def write(
            self,
            messages: list[adapters.ChatMessage],
            *,
            on_text: Callable[[str], None],
            cancel: adapters.Cancel,
        ) -> adapters.WriteStats:
            on_text("before")
            _hide(story, change)
            cancel.check()  # nobody has looked yet
            if first_look == "detail":
                with pytest.raises(answers.AnswerNotFound):
                    answers.get_answer(job.id)
            elif first_look == "stop":
                with pytest.raises(answers.AnswerNotFound):
                    answers.stop_answer(job.id)
            elif first_look == "history":
                assert answers.recent_answers() == []
            following = answers.start_answer("Other", scope=SearchScope.ALL, page_id=None)
            assert following.state is answers.AnswerState.SEARCHING
            with pytest.raises(adapters.AnswerCancelled):
                cancel.check()
            on_text("after")
            written.append(answers._jobs[job.id].text)
            raise adapters.AnswerCancelled

    answers.run_answer(job, embedder=adapters.UnconfiguredEmbedder(), writer=Writer())
    assert written == ["before"]
    assert answers._jobs[job.id].state is answers.AnswerState.STOPPED
    with pytest.raises(answers.AnswerNotFound):
        answers.get_answer(job.id)


@pytest.mark.parametrize("change", ["mark", "trash"])
def test_a_source_hidden_after_the_gathering_is_not_sent_to_the_writer(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    story = entry(STORY, "Quartz", review="Quartz is blue.")
    job = answers.start_answer("Quartz", scope=SearchScope.ALL, page_id=None)
    calls: list[object] = []

    def gather_then_hide(
        question: str,
        *,
        scope: SearchScope,
        page_id: UUID | None,
        embedder: adapters.Embedder,
        limits: SourceLimits = NO_LIMITS,
    ) -> Gathered:
        gathered = gather_sources(
            question, scope=scope, page_id=page_id, embedder=embedder, limits=limits
        )
        assert gathered.sources
        _hide(story, change)
        return gathered

    class Writer:
        def write(
            self,
            messages: list[adapters.ChatMessage],
            *,
            on_text: Callable[[str], None],
            cancel: adapters.Cancel,
        ) -> adapters.WriteStats:
            calls.append(messages)
            return adapters.WriteStats(0, 0)

    monkeypatch.setattr(answers, "gather_sources", gather_then_hide)
    answers.run_answer(job, embedder=adapters.UnconfiguredEmbedder(), writer=Writer())
    assert calls == []
    assert answers._jobs[job.id].state is answers.AnswerState.STOPPED


@pytest.mark.parametrize("question", ["Quartz", "Quartz Secretgenre", "CANARY-PRIVATE Quartz"])
@pytest.mark.parametrize("scope", list(SearchScope))
def test_an_nsfw_entry_never_reaches_the_model(
    scope: SearchScope, question: str, inline_answers: None, settings: Settings, tmp_path: Path
) -> None:
    group = services.create_group(mode=PRIVATE, name="Synthetic genres")
    shared = services.create_tag(group.pk, mode=PRIVATE, name="Quartz")
    secret = services.create_tag(group.pk, mode=PRIVATE, name="Secretgenre")
    for kind in KINDS:
        shown = entry(kind, "Quartz shown", review="Quartz plainmarker")
        services.tag_entry(shown.pk, shared.pk, mode=PRIVATE, now=NOW)
        hidden = entry(kind, "Quartz hiddenword", review="Quartz hiddenword", nsfw=True)
        for tag in (shared, secret):
            services.tag_entry(hidden.pk, tag.pk, mode=PRIVATE, now=NOW)
        leftover_chunk(hidden, "Quartz hiddenword CANARY-PRIVATE")
    scan(tmp_path, {"CORE/Quartz page.md": "Quartz plainmarker"})
    owner = make_owner_client()
    with ollama_stub() as (url, requests):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "echo"
        locked = ask(owner, question, scope=scope).json()
        unlock(owner)
        unlocked = ask(owner, question, scope=scope).json()

    for answer in (locked, unlocked):
        assert answer["state"] == "done"
        assert "plainmarker" in answer["text"]  # the echo shows what the model was given
        assert answer["tags"] == ["Quartz"]  # a tag only on NSFW entries is not known here
    chats = [str(body) for path, body in requests if path == "/api/chat"]
    assert len(chats) == 2
    assert chats[0] == chats[1]
    given = str(requests).replace(question, "")
    assert "hiddenword" not in given
    assert "CANARY-PRIVATE" not in given
    same = ("text", "citations", "tags", "state", "words_only", "note")
    assert [locked[key] for key in same] == [unlocked[key] for key in same]


def test_removed_source_tag_cannot_survive_in_cached_public_text(
    inline_answers: None,
    settings: Settings,
) -> None:
    story = entry(STORY, "Quartz", review="Quartz is blue.")
    group = services.create_group(mode=PRIVATE, name="Synthetic tags")
    tag = services.create_tag(group.pk, mode=PRIVATE, name="CANARY-PRIVATE sample")
    services.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    owner = make_owner_client()
    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "echo"
        created = ask(owner, "Quartz").json()
    assert created["tags"] == []
    assert tag.name in created["text"]

    services.untag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW + timedelta(seconds=1))

    route = f"{API}/{created['id']}"
    assert owner.get(route).status_code == 404
    assert owner.post(f"{route}/stop").status_code == 404
    assert owner.get(API).json() == []


@pytest.mark.django_db(transaction=True)
def test_answer_embeds_question_on_cpu(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    answer_worker_db: Callable[[], None],
) -> None:
    from apps.assistant import answers
    from apps.assistant.models import Chunk

    monkeypatch.setattr(answers, "_jobs", {})
    story = entry(STORY, "Quartz", review="Study Quartz")
    Chunk.objects.filter(page_id=story.pk).update(
        vector=adapters.pack([1.0, 0.0]), vector_model="bge-m3"
    )
    with ollama_stub(lambda texts: [[1.0, 0.0] for _ in texts]) as (url, requests):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "cite"
        job = answers.start_answer("Quartz", scope=SearchScope.ALL, page_id=None)
        answer_worker_db()
        assert answers.get_answer(job.id).state is answers.AnswerState.DONE

    [embed_body] = [body for path, body in requests if path == "/api/embed"]
    assert isinstance(embed_body, dict)
    assert embed_body["options"] == {"num_gpu": 0}


def test_api_limits_defaults_cleaning_and_not_sent_to_model(
    inline_answers: None, settings: Settings, tmp_path: Path
) -> None:
    scan(
        tmp_path,
        {
            "CORE/Canon.md": "Quartz linh văn của Bạch Lão.",
            "IDEAS/Draft.md": "Quartz linh văn của Bạch Lão.",
        },
    )
    owner = make_owner_client()
    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "echo"
        plain = ask(owner, "Quartz").json()
        assert plain["only_canon"] is False
        assert plain["must_have"] == []
        assert plain["must_not_have"] == []

        limited = ask(
            owner,
            "Quartz",
            only_canon=True,
            must_have=["", "   ", " linh  văn ", "LINH-VĂN", "Ba\u0323ch   La\u0303o"],
            must_not_have=[" ngược ", "NGƯỢC", ""],
        )
        split_commas = ask(
            owner,
            "Quartz",
            must_have=["linh,văn", "Bạch Lão"],
        )
    assert limited.status_code == 202
    data = limited.json()
    assert data["only_canon"] is True
    assert data["must_have"] == ["linh văn", "Bạch Lão"]
    assert data["must_not_have"] == ["ngược"]
    assert data["state"] == "done"
    assert [citation["title"] for citation in data["citations"]] == ["Canon"]
    # The model is never told of the limits.
    assert "ngược" not in data["text"]
    assert "Giới hạn" not in data["text"]
    assert split_commas.status_code == 202
    assert split_commas.json()["must_have"] == ["linh", "văn", "Bạch Lão"]


def test_api_limits_validation_errors_precedence_and_before_busy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from apps.assistant import answers

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(answers, "_spawn", lambda job: None)
    pages = scan(
        tmp_path,
        {
            "CORE/Canon.md": "Canon text.",
            "IDEAS/Draft.md": "Draft text.",
            "DOCS/Guide.md": "Guide text.",
        },
    )
    owner = make_owner_client()

    # Exact 200 characters passes (single word and multiple joined by ",").
    exact_single = ask(owner, "Quartz", must_have=["a" * 200])
    assert exact_single.status_code == 202
    answers._jobs.clear()
    exact_joined = ask(owner, "Quartz", must_not_have=["a" * 100, "b" * 99])
    assert exact_joined.status_code == 202
    answers._jobs.clear()
    canon_page = ask(owner, "Quartz", page_id=str(pages["Canon"].pk), only_canon=True)
    assert canon_page.status_code == 202

    # Leave the canon_page job running so every validation check also proves it runs before busy.
    cases: list[tuple[dict[str, object], int, str | None]] = [
        (
            {"must_have": ["!!"]},
            422,
            "Phải có từ: gõ từ có chữ hoặc số, ngăn cách bằng dấu phẩy.",
        ),
        (
            {"must_not_have": ["!!"]},
            422,
            "Không được có từ: gõ từ có chữ hoặc số, ngăn cách bằng dấu phẩy.",
        ),
        (
            {"must_have": ["a" * 201]},
            422,
            "Phải có từ: gõ ngắn hơn (tối đa 200 ký tự).",
        ),
        (
            {"must_have": ["a" * 100, "b" * 100]},
            422,
            "Phải có từ: gõ ngắn hơn (tối đa 200 ký tự).",
        ),
        (
            {"must_not_have": ["a" * 201]},
            422,
            "Không được có từ: gõ ngắn hơn (tối đa 200 ký tự).",
        ),
        (
            {"page_id": str(pages["Canon"].pk), "must_have": ["linh"]},
            422,
            "Khi hỏi về một trang thì không dùng được “Phải có từ” và “Không được có từ”. "
            "Bỏ các từ đó hoặc hỏi chung.",
        ),
        (
            {"page_id": str(pages["Canon"].pk), "must_not_have": ["ngược"]},
            422,
            "Khi hỏi về một trang thì không dùng được “Phải có từ” và “Không được có từ”. "
            "Bỏ các từ đó hoặc hỏi chung.",
        ),
        (
            {"page_id": str(pages["Draft"].pk), "only_canon": True},
            422,
            "Trang này chưa canon. Bỏ chọn “Chỉ canon” rồi hỏi lại.",
        ),
        (
            {"page_id": str(pages["Guide"].pk), "only_canon": True},
            422,
            "Trang này chưa canon. Bỏ chọn “Chỉ canon” rồi hỏi lại.",
        ),
        # 404 for an unknown page comes before words-with-page and non-canon checks.
        (
            {"page_id": "00000000-0000-0000-0000-000000000000", "must_have": ["linh"]},
            404,
            None,
        ),
        (
            {"page_id": "00000000-0000-0000-0000-000000000000", "only_canon": True},
            404,
            None,
        ),
    ]
    for extra, status, detail in cases:
        response = ask(owner, "Quartz", **extra)
        assert response.status_code == status, extra
        if detail is not None:
            assert response.json() == {"detail": detail}, extra


@pytest.mark.parametrize(
    ("scope", "only_canon", "must_have", "must_not_have", "expected"),
    [
        (
            SearchScope.ALL,
            True,
            (),
            (),
            "Không tìm thấy nguồn nào cho câu hỏi này trong giới hạn đã đặt. "
            "Bấm “Sửa câu hỏi này” để bớt giới hạn.",
        ),
        (
            SearchScope.ALL,
            False,
            ("khôngcó",),
            (),
            "Không tìm thấy nguồn nào cho câu hỏi này trong giới hạn đã đặt. "
            "Xem lại chính tả và dấu của các từ, hoặc bấm “Sửa câu hỏi này” để bớt giới hạn.",
        ),
        (
            SearchScope.ALL,
            False,
            (),
            ("quartz",),
            "Không tìm thấy nguồn nào cho câu hỏi này trong giới hạn đã đặt. "
            "Xem lại chính tả và dấu của các từ, hoặc bấm “Sửa câu hỏi này” để bớt giới hạn.",
        ),
        (
            SearchScope.FICTION,
            True,
            ("khôngcó",),
            (),
            "Không tìm thấy nguồn nào cho câu hỏi này trong giới hạn đã đặt. "
            "Xem lại chính tả và dấu của các từ, hoặc bấm “Sửa câu hỏi này” để bớt giới hạn.",
        ),
        (
            SearchScope.ALL,
            False,
            (),
            (),
            "Không tìm thấy nguồn nào cho câu hỏi này. Thử hỏi cách khác.",
        ),
        (
            SearchScope.FICTION,
            False,
            (),
            (),
            "Không tìm thấy nguồn nào cho câu hỏi này. Thử hỏi cách khác hoặc chọn “Tất cả”.",
        ),
    ],
)
def test_no_sources_texts_with_and_without_limits_never_call_writer(
    scope: SearchScope,
    only_canon: bool,
    must_have: tuple[str, ...],
    must_not_have: tuple[str, ...],
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from apps.assistant import answers

    scan(tmp_path, {"IDEAS/Quartz.md": "Quartz draft only."})
    monkeypatch.setattr(answers, "_jobs", {})

    class Writer:
        def write(
            self,
            messages: list[adapters.ChatMessage],
            *,
            on_text: Callable[[str], None],
            cancel: adapters.Cancel,
        ) -> adapters.WriteStats:
            pytest.fail("No source should call the writer")

    monkeypatch.setattr(
        answers,
        "_spawn",
        lambda job: answers.run_answer(
            job, embedder=adapters.UnconfiguredEmbedder(), writer=Writer()
        ),
    )
    question = "Quartz" if (only_canon or must_have or must_not_have) else "NothingMatches"
    job = answers.start_answer(
        question,
        scope=scope,
        page_id=None,
        limits=SourceLimits(
            only_canon=only_canon, must_have=must_have, must_not_have=must_not_have
        ),
    )
    assert job.state is answers.AnswerState.NO_SOURCES
    assert job.state_text == expected


def test_limit_words_are_never_logged(
    inline_answers: None,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    entry(STORY, "Quartz", review="Quartz CANARY-PRIVATE kept")
    owner = make_owner_client()
    with ollama_stub() as (url, _):
        settings.OLLAMA_URL, settings.ANSWER_MODEL = url, "cite"
        done = ask(
            owner,
            "Quartz",
            must_have=["CANARY-PRIVATE"],
            must_not_have=["SECRET-EXCLUDED-WORD"],
        )
        assert done.status_code == 202
        empty = ask(owner, "Quartz", must_have=["SECRET-MISSING-WORD"])
        assert empty.status_code == 202
        bad = ask(owner, "Quartz", must_have=["SECRET-LONG-" + "x" * 200])
        assert bad.status_code == 422

    for secret in ("CANARY-PRIVATE", "SECRET-EXCLUDED-WORD", "SECRET-MISSING-WORD", "SECRET-LONG"):
        assert secret not in caplog.text
        assert secret.lower() not in caplog.text


def test_no_sources_with_note_hides_when_its_evidence_becomes_nsfw(
    inline_answers: None,
    settings: Settings,
) -> None:
    settings.OLLAMA_URL = None
    story = entry(STORY, "Mùa Đông", review="Có từđặcbiệt và CANARY-PRIVATE ở đây.")
    owner = make_owner_client()

    with_note = ask(owner, "KhôngKhớpCâuHỏi", scope=STORY, must_have=["từđặcbiệt"])
    assert with_note.status_code == 202
    with_note_data = with_note.json()
    assert with_note_data["state"] == "no_sources"
    assert with_note_data["citations"] == []
    assert with_note_data["note"] == "Chỉ tìm theo từ: chưa đặt Ollama cho app này."
    route = f"{API}/{with_note_data['id']}"
    assert owner.get(route).status_code == 200
    assert owner.get(route).json()["note"] == with_note_data["note"]

    services.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=NOW + timedelta(seconds=1))
    for private in (False, True):
        if private:
            unlock(owner)
        detail = owner.get(route)
        recent = owner.get(API)
        assert detail.status_code == 404
        assert recent.json() == []
        assert "CANARY-PRIVATE" not in detail.content.decode()
        assert "CANARY-PRIVATE" not in recent.content.decode()
    empty_form = owner.get(
        f"/admin/assistant/chunk/ask/?from={with_note_data['id']}"
    ).content.decode()
    assert "KhôngKhớpCâuHỏi" not in empty_form
    assert "từđặcbiệt" not in empty_form
    assert "CANARY-PRIVATE" not in empty_form

    # Nothing passed the limits: no evidence revision is kept and the job stays readable.
    other = entry(STORY, "Mùa Xuân", review="Văn bản khác CANARY-PRIVATE.")
    nothing_left = ask(owner, "KhôngKhớpCâuHỏi", scope=STORY, must_have=["khôngcóởđâu"])
    assert nothing_left.status_code == 202
    nothing_left_data = nothing_left.json()
    assert nothing_left_data["note"] is None
    services.set_nsfw(other.pk, mode=PRIVATE, nsfw=True, now=NOW + timedelta(seconds=2))
    kept_detail = owner.get(f"{API}/{nothing_left_data['id']}")
    kept_recent = owner.get(API)
    assert kept_detail.status_code == 200
    assert "CANARY-PRIVATE" not in kept_detail.content.decode()
    assert "CANARY-PRIVATE" not in kept_recent.content.decode()
