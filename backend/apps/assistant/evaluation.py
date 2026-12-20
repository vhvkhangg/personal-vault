"""Validate and measure the local assistant against a PUBLIC question set."""

from dataclasses import asdict, dataclass, field, fields, replace
from enum import StrEnum
from json import JSONDecodeError, dumps, loads
from math import ceil
from statistics import median
from threading import Timer
from time import monotonic
from unicodedata import normalize
from uuid import UUID

from apps.assistant.adapters import (
    NUM_CTX,
    AnswerCancelled,
    AnswerModelMissing,
    AnswerWriter,
    Cancel,
    Embedder,
    EmbedModelMissing,
    OllamaBusy,
    OllamaNotConfigured,
    OllamaUnavailable,
)
from apps.assistant.answers import (
    NO_TEXT,
    AnswerState,
    elapsed_text,
    problem_text,
    question_message,
    short_state,
)
from apps.assistant.entry_sources import indexed_kinds
from apps.assistant.prompts import AnswerText, build_messages, parse_answer
from apps.assistant.retrieval import Gathered, Source, context_visible, gather_sources
from apps.assistant.selectors import SearchScope, WordsOnly, visible_chunks
from apps.reader.selectors import visible_pages
from shared.privacy import PrivacyMode
from shared.text import has_letter_or_digit, normalize_name

_PUBLIC = PrivacyMode.PUBLIC
_STOP_ERRORS = (OllamaUnavailable, EmbedModelMissing, AnswerModelMissing, OllamaNotConfigured)
_EMBED_ERRORS = {
    WordsOnly.BUSY: OllamaBusy,
    WordsOnly.UNAVAILABLE: OllamaUnavailable,
    WordsOnly.MODEL_MISSING: EmbedModelMissing,
    WordsOnly.NOT_CONFIGURED: OllamaNotConfigured,
}


class QuestionKind(StrEnum):
    FACT = "fact"
    PAGE = "page"
    TAGS = "tags"
    NOT_CANON = "not_canon"
    NOT_FOUND = "not_found"


@dataclass(frozen=True)
class Question:
    id: str
    kind: QuestionKind
    question: str
    scope: SearchScope
    page_id: UUID | None
    page_title: str | None
    expect: frozenset[UUID]
    words: tuple[str, ...]


class QuestionFileError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def _page(path: str) -> tuple[UUID, str]:
    page = visible_pages(mode=_PUBLIC).filter(path=normalize("NFC", path)).first()
    if page is None:
        raise ValueError(f"không thấy trang {path}.")
    return page.pk, page.title


def _source_id(reference: str) -> UUID:
    if not reference.startswith("entry:"):
        return _page(reference)[0]
    title = reference.removeprefix("entry:")
    matches = list(
        visible_chunks(mode=_PUBLIC)
        .filter(source__in=indexed_kinds(), title=normalize("NFC", title))
        .order_by()
        .values_list("page_id", flat=True)
        .distinct()[:2]
    )
    if not matches:
        raise ValueError(f"không thấy mục {title}.")
    if len(matches) > 1:
        raise ValueError(f"có nhiều mục tên {title}.")
    return matches[0]


def _string_list(value: object, name: str, problems: list[str]) -> tuple[str, ...]:
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    problems.append(f"“{name}” cần là danh sách chuỗi.")
    return ()


def _validate(
    row: dict[str, object], n: int, seen: set[str], problems: list[str]
) -> Question | None:
    local: list[str] = []
    key = row.get("id")
    if not isinstance(key, str) or not 1 <= len(key) <= 20 or not key.strip():
        local.append("thiếu “id”.")
        key = str(n)
    elif key in seen:
        local.append("trùng id.")
    else:
        seen.add(key)

    kind_value = row.get("kind")
    kind = next((kind for kind in QuestionKind if kind.value == kind_value), None)
    if kind is None:
        local.append(f"“kind” không hợp lệ: {kind_value}.")
    question = row.get("question")
    if not isinstance(question, str) or not question:
        local.append("thiếu “question”.")
        question = ""
    else:
        question = normalize("NFC", question)
        if message := question_message(question):
            local.append(message)

    page_id = None
    page_title = None
    if kind is QuestionKind.PAGE:
        page = row.get("page")
        if not isinstance(page, str) or not page:
            local.append("loại “page” cần “page”.")
        else:
            try:
                page_id, page_title = _page(page)
            except ValueError as error:
                local.append(str(error))
    elif "page" in row:
        local.append("chỉ loại “page” mới có “page”.")

    scope_value = row.get("scope", SearchScope.ALL)
    scope = next((scope for scope in SearchScope if scope.value == scope_value), None)
    if scope is None:
        local.append(f"“scope” không hợp lệ: {scope_value}.")
    if kind is QuestionKind.PAGE and "scope" in row:
        local.append("không dùng “scope” cùng “page”.")

    expect = set[UUID]()
    words: tuple[str, ...] = ()
    if kind is QuestionKind.NOT_FOUND:
        if "expect" in row or "words" in row:
            local.append("loại “not_found” không có “expect” hay “words”.")
    else:
        references = _string_list(row.get("expect", []), "expect", local)
        if (
            kind in (QuestionKind.FACT, QuestionKind.TAGS, QuestionKind.NOT_CANON)
            and not references
        ):
            local.append("cần ít nhất một nguồn trong “expect”.")
        for reference in references:
            try:
                expect.add(_source_id(reference))
            except ValueError as error:
                local.append(str(error))
        words = _string_list(row.get("words", []), "words", local)

    problems.extend(f"Câu {key}: {problem}" for problem in local)
    if local or kind is None or scope is None:
        return None
    return Question(key, kind, question, scope, page_id, page_title, frozenset(expect), words)


def load_questions(text: str) -> list[Question]:
    try:
        data = loads(text)
    except JSONDecodeError as error:
        raise QuestionFileError(
            [f"File câu hỏi không phải JSON hợp lệ (dòng {error.lineno}, cột {error.colno})."]
        ) from None
    rows = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise QuestionFileError(["File câu hỏi cần một danh sách “questions”."])
    questions = []
    seen: set[str] = set()
    problems: list[str] = []
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            problems.append(f"Câu {n}: thiếu “id”.")
        elif question := _validate(row, n, seen, problems):
            questions.append(question)
    if problems:
        raise QuestionFileError(problems)
    return questions


def select(questions: list[Question], only: str | None) -> list[Question]:
    if only is None:
        return questions
    requested = dict.fromkeys(key.strip() for key in only.split(","))
    missing = requested.keys() - {question.id for question in questions}
    if missing:
        raise QuestionFileError(
            [f"Câu {key} trong --only không có trong file." for key in requested if key in missing]
        )
    return [question for question in questions if question.id in requested]


@dataclass(frozen=True)
class AnswerScore:
    cited: bool | None
    words: float
    refused: bool
    canon: bool
    markdown: bool
    passed: bool


def score_sources(
    expected: frozenset[UUID], sources: tuple[Source, ...]
) -> tuple[float | None, int | None]:
    if not expected:
        return None, None
    matches = [source for source in sources if source.id in expected]
    return len({source.id for source in matches}) / len(expected), min(
        (source.number for source in matches), default=None
    )


def score_answer(
    kind: QuestionKind,
    parsed: AnswerText,
    expected_numbers: set[int] | None,
    words: tuple[str, ...],
    *,
    state: AnswerState,
) -> AnswerScore:
    plain = "".join(part for part in parsed.parts if isinstance(part, str))
    normalized = normalize_name(plain)
    cited = bool(parsed.cited & expected_numbers) if expected_numbers is not None else None
    share = sum(normalize_name(word) in normalized for word in words) / len(words) if words else 1.0
    refused = normalized == normalize_name("Không tìm thấy trong nguồn.")
    canon = "chưa canon" in normalized
    markdown = "**" in plain or any(
        line.lstrip().startswith(("#", "-", "*", "1.")) for line in plain.splitlines()
    )
    correct = (
        refused
        if kind is QuestionKind.NOT_FOUND
        else not refused
        and cited is not False
        and share == 1
        and (kind is not QuestionKind.NOT_CANON or canon)
    )
    return AnswerScore(
        cited,
        share,
        refused,
        canon,
        markdown,
        state is AnswerState.DONE and not markdown and correct,
    )


@dataclass(frozen=True)
class ResultSource:
    number: int
    title: str
    location: str
    expected: bool


@dataclass(frozen=True)
class _Evidence:
    gathered: Gathered
    page_id: UUID | None

    def visible(self) -> bool:
        page_ids = self.gathered.fact_pages
        if self.page_id is not None:
            page_ids |= {self.page_id}
        return context_visible(
            self.gathered.sources,
            mode=_PUBLIC,
            page_ids=page_ids,
            tag_ids=self.gathered.tag_ids,
            revisions=self.gathered.revisions,
        )


@dataclass(frozen=True)
class QuestionResult:
    id: str
    kind: QuestionKind
    question: str
    sources: tuple[ResultSource, ...] = ()
    found: float | None = None
    first: int | None = None
    words_only: WordsOnly | None = None
    state: AnswerState | None = None
    text: str | None = None
    cited: bool | None = None
    words: float | None = None
    refused: bool | None = None
    canon: bool | None = None
    markdown: bool | None = None
    passed: bool | None = None
    gather_seconds: float = 0.0
    first_word_seconds: float | None = None
    total_seconds: float = 0.0
    prompt_tokens: int | None = None
    answer_tokens: int | None = None
    problem: str | None = None
    _evidence: _Evidence | None = field(default=None, repr=False, compare=False)

    @property
    def cut(self) -> bool:
        return self.prompt_tokens is not None and self.prompt_tokens >= NUM_CTX


def check_visibility(result: QuestionResult) -> QuestionResult:
    if result._evidence is None or result._evidence.visible():
        return result
    return QuestionResult(
        result.id,
        result.kind,
        result.question,
        found=0.0 if result.found is not None else None,
        state=AnswerState.FAILED,
        passed=False if result.passed is not None else None,
        gather_seconds=result.gather_seconds,
        total_seconds=result.total_seconds,
        problem="Nguồn thay đổi trong lúc đánh giá. Chạy lại.",
    )


def vector_problem_text(status: int) -> str:
    return f"Ollama báo lỗi khi tính vector (mã {status}). Chạy lại sau."


def run_question(
    question: Question, *, embedder: Embedder, writer: AnswerWriter | None, system: str
) -> QuestionResult:
    start = monotonic()
    cancel = Cancel()
    gathered = Gathered()
    gather_ended = None
    state = None
    problem = None
    pieces: list[str] = []
    first_word = None
    stats = None

    def on_text(piece: str) -> None:
        nonlocal first_word
        pieces.append(piece)
        if first_word is None:
            parsed = parse_answer("".join(pieces), len(gathered.sources))
            if any(isinstance(part, str) and has_letter_or_digit(part) for part in parsed.parts):
                first_word = monotonic() - start

    try:
        gathered = gather_sources(
            question.question,
            mode=_PUBLIC,
            scope=question.scope,
            page_id=question.page_id,
            embedder=embedder,
        )
        gather_ended = monotonic()
        if gathered.words_only in _EMBED_ERRORS:
            raise _EMBED_ERRORS[gathered.words_only]()
        if gathered.words_only is WordsOnly.FAILED:
            state = AnswerState.FAILED
            problem = vector_problem_text(gathered.embed_failure_status or 0)
        elif writer is not None:
            if not gathered.sources:
                state = AnswerState.NO_SOURCES
            else:
                cancel.check()
                timer = Timer(cancel.seconds_left(), cancel.cancel)
                timer.daemon = True
                timer.start()
                try:
                    stats = writer.write(
                        build_messages(
                            question.question,
                            gathered.sources,
                            gathered.facts,
                            page_title=question.page_title,
                            system=system,
                        ),
                        on_text=on_text,
                        cancel=cancel,
                    )
                    cancel.check()
                finally:
                    timer.cancel()
                state = AnswerState.DONE
    except _STOP_ERRORS:
        raise
    except AnswerCancelled:
        state = AnswerState.TIMED_OUT
    except Exception as error:
        state, problem = AnswerState.FAILED, problem_text(error)

    ended = monotonic()
    sources = tuple(
        ResultSource(source.number, source.title, source.location, source.id in question.expect)
        for source in gathered.sources
    )
    found, first = score_sources(question.expect, gathered.sources)
    parsed = parse_answer("".join(pieces), len(sources))
    if state is AnswerState.DONE and not any(
        isinstance(part, str) and part.strip() for part in parsed.parts
    ):
        state, problem = AnswerState.FAILED, NO_TEXT
    text = score = None
    if writer is not None and state is not None:
        text = "".join(f"[{part}]" if isinstance(part, int) else part for part in parsed.parts)
        numbers = (
            {source.number for source in sources if source.expected} if question.expect else None
        )
        score = score_answer(question.kind, parsed, numbers, question.words, state=state)
    result = QuestionResult(
        id=question.id,
        kind=question.kind,
        question=question.question,
        sources=sources,
        found=found,
        first=first,
        words_only=gathered.words_only,
        state=state,
        text=text,
        gather_seconds=(gather_ended or ended) - start,
        first_word_seconds=first_word,
        total_seconds=ended - start,
        prompt_tokens=stats.prompt_tokens if stats else None,
        answer_tokens=stats.answer_tokens if stats else None,
        problem=problem,
        _evidence=_Evidence(gathered, question.page_id)
        if gathered.sources or gathered.facts
        else None,
    )
    if score is not None:
        result = replace(
            result,
            cited=score.cited,
            words=score.words,
            refused=score.refused,
            canon=score.canon,
            markdown=score.markdown,
            passed=score.passed,
        )
    return result


@dataclass(frozen=True)
class PassCount:
    passes: int
    total: int


@dataclass(frozen=True)
class Summary(PassCount):
    by_kind: dict[QuestionKind, PassCount]
    found: float | None
    mrr: float | None
    median_seconds: float
    p90_seconds: float
    max_seconds: float
    median_prompt_tokens: float | None
    cut: int
    timed_out: int
    failed: int


def summary(results: list[QuestionResult]) -> Summary:
    scored = [result for result in results if result.found is not None]
    times = sorted(result.total_seconds for result in results)
    tokens = [result.prompt_tokens for result in results if result.prompt_tokens is not None]
    by_kind = {}
    for kind in QuestionKind:
        rows = [result for result in results if result.kind is kind]
        if rows:
            by_kind[kind] = PassCount(sum(bool(result.passed) for result in rows), len(rows))
    return Summary(
        sum(bool(result.passed) for result in results),
        len(results),
        by_kind,
        sum(result.found or 0 for result in scored) / len(scored) if scored else None,
        sum(1 / result.first if result.first else 0 for result in scored) / len(scored)
        if scored
        else None,
        median(times) if times else 0.0,
        times[ceil(0.9 * len(times)) - 1] if times else 0.0,
        times[-1] if times else 0.0,
        median(tokens) if tokens else None,
        sum(result.cut for result in results),
        sum(result.state is AnswerState.TIMED_OUT for result in results),
        sum(result.state is AnswerState.FAILED for result in results),
    )


def _round_report_times(data: dict[str, object]) -> dict[str, object]:
    return {
        name: round(float(value), 1)
        if name.endswith("_seconds") and isinstance(value, (int, float))
        else value
        for name, value in data.items()
    }


def _result_data(result: QuestionResult) -> dict[str, object]:
    data: dict[str, object] = {
        item.name: getattr(result, item.name) for item in fields(result) if item.name != "_evidence"
    }
    data["sources"] = [asdict(source) for source in result.sources]
    data["cut"] = result.cut
    return _round_report_times(data)


def _summary_data(overall: Summary) -> dict[str, object]:
    return _round_report_times(
        {
            **asdict(overall),
            "by_kind": {kind.value: asdict(count) for kind, count in overall.by_kind.items()},
        }
    )


def report_json(meta: dict[str, object], results: list[QuestionResult], overall: Summary) -> str:
    return (
        dumps(
            {
                "meta": meta,
                "results": [_result_data(result) for result in results],
                "summary": _summary_data(overall),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


def _report_block(values: dict[str, object]) -> str:
    # Render even model output and source titles as literal text in Markdown readers.
    lines = [f"{name}: {value if value is not None else '—'}" for name, value in values.items()]
    return "\n".join(f"    {line}" for line in "\n".join(lines).splitlines())


def report_markdown(
    meta: dict[str, object], results: list[QuestionResult], overall: Summary
) -> str:
    blocks = [
        "# Đánh giá trợ lý",
        _report_block(meta),
        "## Tổng hợp",
        _report_block(_summary_data(overall)),
    ]
    for n, result in enumerate(results, 1):
        data = _result_data(result)
        del data["sources"]
        blocks.extend([f"## Câu {n}", _report_block(data)])
        if result.sources:
            blocks.append("Nguồn")
            blocks.extend(_report_block(asdict(source)) for source in result.sources)
    return "\n\n".join(blocks) + "\n"


def _found_text(found: float | None) -> str:
    return f"{found:.0%}" if found is not None else "—"


def question_line(n: int, total: int, result: QuestionResult, *, sources_only: bool) -> str:
    prefix = f"[{n}/{total}] {result.id}"
    if sources_only:
        return f"{prefix} nguồn đúng {_found_text(result.found)}"
    state = short_state(result.state or AnswerState.FAILED)
    passed = "đạt" if result.passed else "chưa đạt"
    return f"{prefix} {state} sau {elapsed_text(result.total_seconds)} · {passed}"


def summary_line(overall: Summary, path: str, *, sources_only: bool) -> str:
    found = _found_text(overall.found)
    if sources_only:
        mrr = f"{overall.mrr:.2f}" if overall.mrr is not None else "—"
        return f"Nguồn đúng {found} · MRR {mrr} · Báo cáo: {path}"
    return (
        f"Đạt {overall.passes}/{overall.total} câu · nguồn đúng {found} · "
        f"trung vị {elapsed_text(overall.median_seconds)} · "
        f"lâu nhất {elapsed_text(overall.max_seconds)}. Báo cáo: {path}"
    )
