from dataclasses import replace
from json import dumps, loads
from pathlib import Path
from socket import socket
from typing import Any
from unicodedata import normalize

import pytest
from django.test import override_settings

from apps.assistant import adapters
from apps.assistant.answers import AnswerState
from apps.assistant.prompts import SYSTEM_PROMPT, Canon
from apps.assistant.retrieval import Source
from apps.assistant.tests.entries import FILM, STORY, entry
from apps.assistant.tests.ollama import ollama_stub
from apps.assistant.tests.test_retrieval import scan
from shared.ids import new_id


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("text", "problems"),
    [
        ('{\n"questions": }', ["File câu hỏi không phải JSON hợp lệ (dòng 2, cột 14)."]),
        ("{}", ["File câu hỏi cần một danh sách “questions”."]),
        (dumps({"questions": [9]}), ["Câu 1: thiếu “id”."]),
    ],
)
def test_question_file_problems(text: str, problems: list[str]) -> None:
    from apps.assistant.evaluation import QuestionFileError, load_questions

    with pytest.raises(QuestionFileError) as caught:
        load_questions(text)
    assert caught.value.problems == problems


def _row(**fields: Any) -> dict[str, Any]:
    return {"id": "q1", "kind": "not_found", "question": "Mây ở đâu?", **fields}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("row", "problem"),
    [
        (_row(id=""), "Câu 1: thiếu “id”."),
        (_row(id="q" * 21), "Câu 1: thiếu “id”."),
        (_row(kind="bad"), "Câu q1: “kind” không hợp lệ: bad."),
        (_row(question=None), "Câu q1: thiếu “question”."),
        (_row(question=""), "Câu q1: thiếu “question”."),
        (_row(question="?"), "Câu q1: Gõ câu hỏi."),
        (_row(question="a" * 501), "Câu q1: Gõ ngắn hơn (tối đa 500 ký tự)."),
        (_row(kind="page"), "Câu q1: loại “page” cần “page”."),
        (_row(page="CORE/A.md"), "Câu q1: chỉ loại “page” mới có “page”."),
        (_row(scope="elsewhere"), "Câu q1: “scope” không hợp lệ: elsewhere."),
        (
            _row(kind="page", page="CORE/A.md", scope="all"),
            "Câu q1: không dùng “scope” cùng “page”.",
        ),
        (_row(kind="fact"), "Câu q1: cần ít nhất một nguồn trong “expect”."),
        (_row(expect=[]), "Câu q1: loại “not_found” không có “expect” hay “words”."),
        (_row(words=["Mây"]), "Câu q1: loại “not_found” không có “expect” hay “words”."),
        (_row(kind="fact", expect=["CORE/A.md"]), "Câu q1: không thấy trang CORE/A.md."),
        (_row(kind="tags", expect=["entry:Fake"]), "Câu q1: không thấy mục Fake."),
        (_row(kind="page", expect="none"), "Câu q1: “expect” cần là danh sách chuỗi."),
        (_row(kind="page", words=[42]), "Câu q1: “words” cần là danh sách chuỗi."),
    ],
)
def test_question_problems(row: dict[str, Any], problem: str) -> None:
    from apps.assistant.evaluation import QuestionFileError, load_questions

    with pytest.raises(QuestionFileError) as caught:
        load_questions(dumps({"questions": [row]}))
    assert problem in caught.value.problems


@pytest.mark.django_db
def test_all_problems_in_file_order_and_no_partial_result() -> None:
    from apps.assistant.evaluation import QuestionFileError, load_questions

    rows = [_row(), _row(kind="wrong", question=None), _row(id=None), _row(id="q4", scope="x")]
    with pytest.raises(QuestionFileError) as caught:
        load_questions(dumps({"questions": rows}))
    assert caught.value.problems == [
        "Câu q1: trùng id.",
        "Câu q1: “kind” không hợp lệ: wrong.",
        "Câu q1: thiếu “question”.",
        "Câu 3: thiếu “id”.",
        "Câu q4: “scope” không hợp lệ: x.",
    ]


@pytest.mark.django_db
def test_valid_questions_resolve_sources_and_select_ids(tmp_path: Path) -> None:
    from apps.assistant.evaluation import QuestionFileError, load_questions, select

    pages = scan(tmp_path, {"CORE/Mây.md": "Cloud"})
    story = entry(STORY, "Mây", review="Cloud")
    rows = [
        _row(kind="fact", expect=["CORE/Mây.md", "entry:Mây"], words=["Ống"]),
        _row(id="q2", kind="page", page="CORE/Mây.md", expect=[]),
        _row(id="q3", kind="tags", scope=STORY, expect=["entry:Mây"]),
        _row(id="q4", kind="not_canon", expect=["CORE/Mây.md"]),
        _row(id="q5"),
    ]
    first, second, third, *_ = questions = load_questions(dumps({"questions": rows}))

    assert first.expect == {pages["Mây"].pk, story.pk}
    assert first.words == ("Ống",)
    assert second.page_id == pages["Mây"].pk
    assert [question.page_title for question in questions] == [None, "Mây", None, None, None]
    assert second.expect == set()
    assert third.scope == STORY
    assert select(questions, "q3, q1") == [first, third]
    with pytest.raises(QuestionFileError) as caught:
        select(questions, "q6,q7")
    assert caught.value.problems == [f"Câu q{n} trong --only không có trong file." for n in (6, 7)]


@pytest.mark.django_db
def test_decomposed_page_and_expected_references_resolve_to_stored_ids(tmp_path: Path) -> None:
    from apps.assistant.evaluation import load_questions

    pages = scan(tmp_path, {"CORE/Mây.md": "Cloud"})
    story = entry(STORY, "Đám Mây", review="Cloud")
    path = normalize("NFD", "CORE/Mây.md")
    title = normalize("NFD", "entry:Đám Mây")

    [question] = load_questions(
        dumps({"questions": [_row(kind="page", page=path, expect=[path, title])]})
    )

    assert question.page_id == pages["Mây"].pk
    assert question.expect == {pages["Mây"].pk, story.pk}


@pytest.mark.django_db
def test_an_nsfw_entry_does_not_make_a_public_title_ambiguous() -> None:
    from apps.assistant.evaluation import load_questions

    story = entry(STORY, "Shared title")
    entry(FILM, "Shared title", review="CANARY-PRIVATE", nsfw=True)

    [question] = load_questions(
        dumps({"questions": [_row(kind="fact", expect=["entry:Shared title"])]})
    )

    assert question.expect == {story.pk}


@pytest.mark.django_db
def test_hidden_and_ambiguous_sources_are_rejected(tmp_path: Path) -> None:
    from apps.assistant.evaluation import QuestionFileError, load_questions

    scan(tmp_path, {"CORE/CANARY-PRIVATE.md": "Fixture"}, key="unconfigured")
    entry(STORY, "CANARY-PRIVATE", nsfw=True)
    entry(STORY, "Double")
    entry(FILM, "Double")
    row = _row(
        kind="fact", expect=["CORE/CANARY-PRIVATE.md", "entry:CANARY-PRIVATE", "entry:Double"]
    )

    with pytest.raises(QuestionFileError) as caught:
        load_questions(dumps({"questions": [row]}))
    assert caught.value.problems == [
        "Câu q1: không thấy trang CORE/CANARY-PRIVATE.md.",
        "Câu q1: không thấy mục CANARY-PRIVATE.",
        "Câu q1: có nhiều mục tên Double.",
    ]


def test_sources_are_scored_by_distinct_id_and_first_rank() -> None:
    from apps.assistant.evaluation import score_sources

    source = Source(2, "page", new_id(), "Mây", "CORE", None, "", "body", Canon.CANON)
    sources = (replace(source, number=1, id=new_id()), source, replace(source, number=3))

    assert score_sources(frozenset({source.id, new_id()}), sources) == (0.5, 2)
    assert score_sources(frozenset({new_id()}), sources) == (0.0, None)
    assert score_sources(frozenset(), sources) == (None, None)


@pytest.mark.parametrize(
    ("kind", "yes", "no"),
    [
        ("fact", "Máy [2]", "Máy [1]"),
        ("page", "Máy [2]", "Máy"),
        ("tags", "Máy [2]", "Mây [2]"),
        ("not_canon", "Máy chưa canon [2]", "Máy [2]"),
        ("not_found", "Không tìm thấy trong nguồn.", "Một thứ khác."),
    ],
)
def test_pass_requires_the_right_answer_for_each_kind(kind: str, yes: str, no: str) -> None:
    from apps.assistant.evaluation import QuestionKind, score_answer
    from apps.assistant.prompts import parse_answer

    for text, expected in ((yes, True), (no, False)):
        score = score_answer(
            QuestionKind(kind), parse_answer(text, 2), {2}, ("MÁY",), state=AnswerState.DONE
        )
        assert score.passed is expected
    score = score_answer(
        QuestionKind(kind), parse_answer(yes, 2), {2}, ("Máy",), state=AnswerState.FAILED
    )
    assert not score.passed


@pytest.mark.parametrize(
    "text", ["Không tìm thấy trong nguồn", " [1] Không tìm thấy [2] trong nguồn. [1] "]
)
def test_refusal_ignores_citation_marks_and_optional_period(text: str) -> None:
    from apps.assistant.evaluation import QuestionKind, score_answer
    from apps.assistant.prompts import parse_answer

    score = score_answer(
        QuestionKind.NOT_FOUND, parse_answer(text, 2), None, (), state=AnswerState.DONE
    )
    assert score.refused
    assert score.passed
    assert score.cited is None


@pytest.mark.parametrize(
    "marker", ["#heading", "- bullet", "  - bullet", "* thing", "1. Item", "Text **emphasis**"]
)
def test_markdown_markers_prevent_a_pass(marker: str) -> None:
    from apps.assistant.evaluation import QuestionKind, score_answer
    from apps.assistant.prompts import parse_answer

    score = score_answer(
        QuestionKind.PAGE, parse_answer(f"Mây [1]\n{marker}", 1), {1}, (), state=AnswerState.DONE
    )
    assert score.markdown
    assert not score.passed


def test_lookup_only_pass_and_normalized_word_fraction() -> None:
    from apps.assistant.evaluation import QuestionKind, score_answer
    from apps.assistant.prompts import parse_answer

    parsed = parse_answer("<think>other</think>Cốt Truyện chưa có chương nào, CHƯA CANON.", 0)
    score = score_answer(
        QuestionKind.PAGE, parsed, None, ("chưa có chương",), state=AnswerState.DONE
    )
    assert score.passed
    assert score.canon
    assert score.words == 1
    assert score.cited is None
    partial = score_answer(
        QuestionKind.PAGE, parsed, None, ("chưa có chương", "other"), state=AnswerState.DONE
    )
    assert partial.words == 0.5
    assert not partial.passed


def test_keywords_in_a_thinking_only_reply_do_not_count() -> None:
    from apps.assistant.evaluation import QuestionKind, score_answer
    from apps.assistant.prompts import parse_answer

    parsed = parse_answer("Reasoning about Mây [1]</think>", 1)
    score = score_answer(QuestionKind.PAGE, parsed, None, ("Mây",), state=AnswerState.DONE)

    assert score.words == 0.0
    assert not score.passed


def test_summary_excludes_questions_without_expect_from_retrieval_metrics() -> None:
    from apps.assistant.evaluation import QuestionKind, QuestionResult, summary

    first = QuestionResult(
        "q1",
        QuestionKind.FACT,
        "Mây?",
        found=0.5,
        first=2,
        state=AnswerState.DONE,
        passed=True,
        prompt_tokens=adapters.NUM_CTX,
        total_seconds=1,
    )
    results = [
        first,
        replace(
            first,
            id="q2",
            state=AnswerState.TIMED_OUT,
            passed=False,
            total_seconds=2,
            found=0,
            first=None,
            prompt_tokens=None,
        ),
        QuestionResult(
            "q3", QuestionKind.NOT_FOUND, "Mây?", state=AnswerState.FAILED, total_seconds=6
        ),
        QuestionResult(
            "q4",
            QuestionKind.PAGE,
            "Mây?",
            state=AnswerState.DONE,
            passed=True,
            total_seconds=8,
            prompt_tokens=adapters.NUM_CTX - 1,
        ),
    ]
    overall = summary(results)

    assert (overall.passes, overall.total) == (2, 4)
    assert (
        overall.by_kind[QuestionKind.FACT].passes,
        overall.by_kind[QuestionKind.FACT].total,
    ) == (1, 2)
    assert (overall.found, overall.mrr) == (0.25, 0.25)
    assert (overall.median_seconds, overall.p90_seconds, overall.max_seconds) == (4, 8, 8)
    assert (overall.cut, overall.timed_out, overall.failed) == (1, 1, 1)
    assert overall.median_prompt_tokens == adapters.NUM_CTX - 0.5
    assert first.cut
    assert not results[-1].cut


def test_unscored_retrieval_is_not_reported_as_zero_percent() -> None:
    from apps.assistant.evaluation import (
        QuestionKind,
        QuestionResult,
        question_line,
        summary,
        summary_line,
    )

    result = QuestionResult("q1", QuestionKind.PAGE, "Mây?")
    assert question_line(1, 1, result, sources_only=True) == "[1/1] q1 nguồn đúng —"
    assert summary_line(summary([result]), "out.md", sources_only=True) == (
        "Nguồn đúng — · MRR — · Báo cáo: out.md"
    )


def test_reports_round_times_and_use_kind_values() -> None:
    from apps.assistant.evaluation import (
        QuestionKind,
        QuestionResult,
        report_json,
        report_markdown,
        summary,
    )

    result = QuestionResult(
        "q1",
        QuestionKind.FACT,
        "Mây?",
        passed=True,
        gather_seconds=0.234,
        first_word_seconds=0.468,
        total_seconds=1.279,
    )
    overall = summary([result])

    payload = loads(report_json({}, [result], overall))
    markdown = report_markdown({}, [result], overall)

    expected_times = {
        "gather_seconds": 0.2,
        "first_word_seconds": 0.5,
        "total_seconds": 1.3,
        "median_seconds": 1.3,
        "p90_seconds": 1.3,
        "max_seconds": 1.3,
    }
    [row] = payload["results"]
    report_data = row | payload["summary"]
    assert {key: report_data[key] for key in expected_times} == expected_times
    for key, seconds in expected_times.items():
        assert f"    {key}: {seconds}\n" in markdown
    assert payload["summary"]["by_kind"] == {"fact": {"passes": 1, "total": 1}}
    assert "    by_kind: {'fact': {'passes': 1, 'total': 1}}\n" in markdown


@pytest.mark.django_db
def test_page_question_identifies_the_page_to_the_writer(tmp_path: Path) -> None:
    from apps.assistant.evaluation import load_questions, run_question

    scan(tmp_path, {"CORE/Mây.md": "# Ghi chú\nMây ở trên núi."})
    [question] = load_questions(
        dumps(
            {"questions": [_row(kind="page", page="CORE/Mây.md", question="Nhân vật này ở đâu?")]}
        )
    )

    with ollama_stub() as (url, requests), override_settings(OLLAMA_URL=url, ANSWER_MODEL="cite"):
        result = run_question(
            question,
            embedder=adapters.query_embedder(),
            writer=adapters.default_writer(),
            system=SYSTEM_PROMPT,
        )

    assert result.state is AnswerState.DONE
    [chat] = [body for endpoint, body in requests if endpoint == "/api/chat"]
    assert isinstance(chat, dict)
    user = next(message["content"] for message in chat["messages"] if message["role"] == "user")
    assert user.endswith("Trang đang hỏi: Mây\n\nCâu hỏi: Nhân vật này ở đâu?")


@pytest.mark.django_db
def test_page_with_lookup_facts_but_without_sources_skips_the_writer(tmp_path: Path) -> None:
    from apps.assistant.evaluation import load_questions, run_question

    scan(tmp_path, {"CORE/Mây.md": ""})
    [question] = load_questions(dumps({"questions": [_row(kind="page", page="CORE/Mây.md")]}))

    with ollama_stub() as (url, requests), override_settings(OLLAMA_URL=url, ANSWER_MODEL="cite"):
        result = run_question(
            question,
            embedder=adapters.query_embedder(),
            writer=adapters.default_writer(),
            system=SYSTEM_PROMPT,
        )

    assert result.state is AnswerState.NO_SOURCES
    assert not result.sources
    assert result.passed is False
    assert requests == []


@pytest.mark.django_db
def test_question_runs_in_public_and_reports_only_visible_context(tmp_path: Path) -> None:
    from apps.assistant.evaluation import (
        load_questions,
        report_json,
        report_markdown,
        run_question,
        summary,
    )
    from shared.privacy import PrivacyMode

    scan(tmp_path, {"CORE/Cloud.md": "# Mây\nCloud"})
    entry(STORY, "Cloud CANARY-PRIVATE", review="Cloud", nsfw=True)
    [question] = load_questions(
        dumps({"questions": [_row(kind="fact", expect=["CORE/Cloud.md"], question="Cloud?")]})
    )
    with ollama_stub() as (url, requests), override_settings(OLLAMA_URL=url, ANSWER_MODEL="cite"):
        embedder = adapters.query_embedder()
        sources = run_question(question, embedder=embedder, writer=None, system=SYSTEM_PROMPT)
        assert requests == []
        result = run_question(
            question, embedder=embedder, writer=adapters.default_writer(), system=SYSTEM_PROMPT
        )
    assert sources.state is None
    assert sources.passed is None
    assert result.state is AnswerState.DONE
    assert (result.found, result.first, result.cited) == (1, 1, True)
    assert result.text == "<b>Answer</b> [1]\nAnother [1]."
    assert (result.prompt_tokens, result.answer_tokens) == (1, 1)
    assert result.first_word_seconds is not None
    assert 0 <= result.gather_seconds <= result.first_word_seconds <= result.total_seconds
    meta: dict[str, object] = {"sources_only": False}
    reports = [
        report(meta, [result], summary([result])) for report in (report_json, report_markdown)
    ]
    assert "CANARY-PRIVATE" not in str(requests) + "".join(reports)
    from apps.assistant.retrieval import gather_sources

    private = gather_sources(
        "Cloud", mode=PrivacyMode.PRIVATE, scope=question.scope, page_id=None, embedder=embedder
    )
    assert any("CANARY-PRIVATE" in source.title for source in private.sources)


@pytest.mark.django_db
@pytest.mark.parametrize("model", ["midstream", "missing"])
def test_writer_failure_is_recorded_or_stops_for_missing_model(tmp_path: Path, model: str) -> None:
    from apps.assistant.evaluation import load_questions, run_question

    scan(tmp_path, {"CORE/Cloud.md": "Cloud"})
    [question] = load_questions(
        dumps({"questions": [_row(kind="fact", expect=["CORE/Cloud.md"], question="Cloud?")]})
    )
    with ollama_stub() as (url, _), override_settings(OLLAMA_URL=url, ANSWER_MODEL=model):
        embedder, writer = adapters.query_embedder(), adapters.default_writer()
        if model == "missing":
            with pytest.raises(adapters.AnswerModelMissing):
                run_question(question, embedder=embedder, writer=writer, system=SYSTEM_PROMPT)
        else:
            result = run_question(question, embedder=embedder, writer=writer, system=SYSTEM_PROMPT)
            assert result.state is AnswerState.FAILED
            assert result.text == "Text so far [1]"
            assert result.problem == "Ollama báo lỗi khi viết câu trả lời (mã 0). Hỏi lại sau."
            with override_settings(ANSWER_MODEL="cite"):
                next_result = run_question(
                    question,
                    embedder=embedder,
                    writer=adapters.default_writer(),
                    system=SYSTEM_PROMPT,
                )
            assert next_result.state is AnswerState.DONE


@pytest.mark.django_db
@pytest.mark.parametrize("model", ["unavailable", "busy", "missing", "server"])
def test_query_embedding_failure_keeps_the_ollama_error(tmp_path: Path, model: str) -> None:
    from apps.assistant.evaluation import load_questions, run_question
    from apps.assistant.vectors import embed_now

    scan(tmp_path, {"CORE/Cloud.md": "Cloud"})
    [question] = load_questions(
        dumps(
            {
                "questions": [
                    _row(kind="fact", expect=["CORE/Cloud.md"], question="Cloud?"),
                ]
            }
        )
    )
    with ollama_stub() as (url, _), socket() as unavailable:
        embed_now(embedder=adapters.OllamaEmbedder(url, "bge-m3"))
        if model == "busy":

            class Busy:
                def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
                    raise adapters.OllamaBusy

            with pytest.raises(adapters.OllamaBusy):
                run_question(question, embedder=Busy(), writer=None, system=SYSTEM_PROMPT)
            return
        if model == "unavailable":
            unavailable.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{unavailable.getsockname()[1]}"
        embedder = adapters.OllamaEmbedder(url, model)
        if model == "server":
            result = run_question(question, embedder=embedder, writer=None, system=SYSTEM_PROMPT)
            assert result.state is AnswerState.FAILED
            assert result.words_only == "failed"
            assert result.problem == "Ollama báo lỗi khi tính vector (mã 500). Chạy lại sau."
        else:
            error = (
                adapters.OllamaUnavailable if model == "unavailable" else adapters.EmbedModelMissing
            )
            with pytest.raises(error):
                run_question(question, embedder=embedder, writer=None, system=SYSTEM_PROMPT)
