"""Run one local answer at a time and keep the recent jobs in process memory."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from threading import Lock, Thread, Timer
from time import monotonic
from unicodedata import normalize
from uuid import UUID

from django.conf import settings
from django.db import close_old_connections, connection, transaction

from apps.assistant.adapters import (
    NOT_CONFIGURED,
    AnswerModelMissing,
    AnswerWriter,
    Cancel,
    Embedder,
    OllamaBusy,
    OllamaError,
    OllamaFailed,
    OllamaNotConfigured,
    OllamaUnavailable,
    WriteStats,
    default_writer,
    query_embedder,
)
from apps.assistant.prompts import AnswerText, Canon, build_messages, canon_of, parse_answer
from apps.assistant.retrieval import (
    NO_LIMITS,
    Gathered,
    Source,
    SourceLimits,
    context_visible,
    gather_sources,
)
from apps.assistant.selectors import SearchScope, WordsOnly
from apps.reader.selectors import get_page
from shared.clock import SystemClock
from shared.ids import new_id
from shared.text import has_letter_or_digit, normalize_name

_LOG = logging.getLogger(__name__)
_LOCK = Lock()
_ANSWER_LIMIT = 15 * 60
_KEEP = 20
WORDS_MAX_LENGTH = 200
_clock = SystemClock()
BUSY = "Trợ lý đang trả lời một câu hỏi khác. Chờ xong hoặc bấm “Dừng” ở câu đó rồi hỏi lại."
GONE = (
    "Không còn câu trả lời này. Câu trả lời chỉ được giữ đến khi tắt app, "
    "và ẩn đi khi một nguồn của nó thay đổi."
)
_APP_ERROR = "Trả lời bị dừng vì lỗi trong app. Hỏi lại sau."
NO_TEXT = "Ollama không viết gì. Hỏi lại sau."


class AnswerState(StrEnum):
    SEARCHING = "searching"
    WRITING = "writing"
    DONE = "done"
    NO_SOURCES = "no_sources"
    FAILED = "failed"
    STOPPED = "stopped"
    TIMED_OUT = "timed_out"

    @property
    def running(self) -> bool:
        return self in (AnswerState.SEARCHING, AnswerState.WRITING)


class AnswerBusy(Exception):
    pass


class AnswerNotFound(Exception):
    pass


class InvalidQuestion(Exception):
    pass


_SHORT_STATES = {
    AnswerState.SEARCHING: "Đang tìm nguồn",
    AnswerState.WRITING: "Đang viết",
    AnswerState.DONE: "Xong",
    AnswerState.NO_SOURCES: "Không có nguồn",
    AnswerState.FAILED: "Lỗi",
    AnswerState.STOPPED: "Đã dừng",
    AnswerState.TIMED_OUT: "Quá 15 phút",
}


def short_state(state: AnswerState) -> str:
    return _SHORT_STATES[state]


def elapsed_text(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes} phút {seconds} giây" if minutes else f"{seconds} giây"


@dataclass(frozen=True)
class AnswerJob:
    id: UUID
    question: str
    scope: SearchScope
    page_id: UUID | None
    page_title: str | None
    created: datetime
    cancel: Cancel = field(repr=False, compare=False)
    limits: SourceLimits = NO_LIMITS
    state: AnswerState = AnswerState.SEARCHING
    context: Gathered = field(default_factory=Gathered)
    text: str = ""
    problem: str | None = None
    finished: datetime | None = None

    @property
    def sources(self) -> tuple[Source, ...]:
        return self.context.sources

    @property
    def facts(self) -> tuple[str, ...]:
        return self.context.facts

    @property
    def tags(self) -> tuple[str, ...]:
        return self.context.tags

    @property
    def words_only(self) -> WordsOnly | None:
        return self.context.words_only

    @property
    def parsed(self) -> AnswerText:
        return parse_answer(self.text, len(self.sources))

    @property
    def elapsed_seconds(self) -> int:
        return max(0, int(((self.finished or _clock.now()) - self.created).total_seconds()))

    @property
    def short_state(self) -> str:
        return short_state(self.state)

    @property
    def state_text(self) -> str:
        elapsed = elapsed_text(self.elapsed_seconds)
        match self.state:
            case AnswerState.SEARCHING:
                return f"Đang tìm nguồn… Đã chạy {elapsed}."
            case AnswerState.WRITING:
                progress = (
                    "Đang viết câu trả lời…"
                    if self.text
                    else (
                        f"Đang chờ Ollama đọc {len(self.sources)} nguồn "
                        "(lần đầu nạp model có thể mất vài phút)…"
                    )
                )
                return f"{progress} Đã chạy {elapsed}."
            case AnswerState.DONE:
                return f"Xong sau {elapsed}."
            case AnswerState.NO_SOURCES:
                if self.limits.must_have or self.limits.must_not_have:
                    return (
                        "Không tìm thấy nguồn nào cho câu hỏi này trong giới hạn đã đặt. "
                        "Xem lại chính tả và dấu của các từ, hoặc bấm “Sửa câu hỏi này” "
                        "để bớt giới hạn."
                    )
                if self.limits.only_canon:
                    return (
                        "Không tìm thấy nguồn nào cho câu hỏi này trong giới hạn đã đặt. "
                        "Bấm “Sửa câu hỏi này” để bớt giới hạn."
                    )
                retry = "Thử hỏi cách khác"
                if self.page_id is None and self.scope is not SearchScope.ALL:
                    retry += " hoặc chọn “Tất cả”"
                return f"Không tìm thấy nguồn nào cho câu hỏi này. {retry}."
            case AnswerState.STOPPED:
                return "Đã dừng theo yêu cầu."
            case AnswerState.TIMED_OUT:
                return "Đã dừng sau 15 phút vì quá lâu. Phần đã viết và các nguồn vẫn ở dưới."
            case AnswerState.FAILED:
                return self.problem or _APP_ERROR


_jobs: dict[UUID, AnswerJob] = {}


def question_message(question: str) -> str | None:
    if len(question) > 500:
        return "Gõ ngắn hơn (tối đa 500 ký tự)."
    if not has_letter_or_digit(normalize_name(question)):
        return "Gõ câu hỏi."
    return None


def _clean_words(words: Sequence[str], *, label: str) -> tuple[str, ...]:
    cleaned: dict[str, str] = {}
    for item in words:
        for raw in item.split(","):
            word = " ".join(normalize("NFC", raw).split())
            if not word:
                continue
            key = normalize_name(word)
            if not has_letter_or_digit(key):
                raise InvalidQuestion(f"{label}: gõ từ có chữ hoặc số, ngăn cách bằng dấu phẩy.")
            cleaned.setdefault(key, word)
    result = tuple(cleaned.values())
    if len(",".join(result)) > WORDS_MAX_LENGTH:
        raise InvalidQuestion(f"{label}: gõ ngắn hơn (tối đa {WORDS_MAX_LENGTH} ký tự).")
    return result


def start_answer(
    question: str,
    *,
    scope: SearchScope,
    page_id: UUID | None,
    limits: SourceLimits = NO_LIMITS,
) -> AnswerJob:
    question = normalize("NFC", question)
    if problem := question_message(question):
        raise InvalidQuestion(problem)
    limits = SourceLimits(
        only_canon=limits.only_canon,
        must_have=_clean_words(limits.must_have, label="Phải có từ"),
        must_not_have=_clean_words(limits.must_not_have, label="Không được có từ"),
    )
    page = get_page(page_id)[0] if page_id is not None else None
    if page is not None:
        if limits.must_have or limits.must_not_have:
            raise InvalidQuestion(
                "Khi hỏi về một trang thì không dùng được “Phải có từ” và “Không được có từ”. "
                "Bỏ các từ đó hoặc hỏi chung."
            )
        if limits.only_canon and canon_of(page.source, page.folder) is not Canon.CANON:
            raise InvalidQuestion("Trang này chưa canon. Bỏ chọn “Chỉ canon” rồi hỏi lại.")
    with _LOCK:
        running = next((job for job in _jobs.values() if job.state.running), None)
    if running is not None:
        _still_readable(running)  # ends it when its source is hidden now
    with _LOCK:
        if any(job.state.running for job in _jobs.values()):
            raise AnswerBusy
        job = AnswerJob(
            new_id(),
            question,
            scope,
            page_id,
            page.title if page is not None else None,
            _clock.now(),
            Cancel(_ANSWER_LIMIT),
            limits=limits,
        )
        _jobs[job.id] = job
        if len(_jobs) > _KEEP:
            del _jobs[next(iter(_jobs))]
    _spawn(job)
    with _LOCK:
        return _jobs.get(job.id, job)


def _finish_locked(job: AnswerJob, state: AnswerState, problem: str | None = None) -> None:
    if not job.state.running:
        return
    if job.cancel.seconds_left() == 0:
        state, problem = AnswerState.TIMED_OUT, None
    if state in (AnswerState.STOPPED, AnswerState.TIMED_OUT):
        job.cancel.cancel()
    _jobs[job.id] = replace(job, state=state, problem=problem, finished=_clock.now())


def _finish(job_id: UUID, state: AnswerState, problem: str | None = None) -> None:
    with _LOCK:
        if (job := _jobs.get(job_id)) is not None:
            _finish_locked(job, state, problem)


def _spawn(job: AnswerJob) -> None:
    # Same background-thread pattern as vector indexing, with a separate deadline timer.
    timer = Timer(job.cancel.seconds_left(), _finish, args=(job.id, AnswerState.TIMED_OUT))
    timer.daemon = True

    def work() -> None:
        try:
            close_old_connections()
            run_answer(job, embedder=query_embedder(), writer=default_writer())
        except Exception as error:
            _finish(job.id, AnswerState.FAILED, _APP_ERROR)
            _LOG.warning("Answer worker failed id=%s type=%s", job.id, type(error).__name__)
        finally:
            timer.cancel()
            close_old_connections()
            connection.close()

    worker = Thread(target=work, name="pv-answer", daemon=True)
    try:
        timer.start()
        worker.start()
    except RuntimeError:
        timer.cancel()
        _finish(job.id, AnswerState.FAILED, _APP_ERROR)
        _LOG.warning("Answer worker could not start id=%s", job.id)


def problem_text(error: Exception) -> str:
    match error:
        case OllamaNotConfigured():
            return NOT_CONFIGURED
        case OllamaBusy():
            return "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Hỏi lại sau ít phút."
        case OllamaUnavailable():
            return f"Không kết nối được Ollama ở {settings.OLLAMA_URL}. Mở Ollama rồi hỏi lại."
        case AnswerModelMissing():
            model = settings.ANSWER_MODEL
            return (
                f"Ollama chưa có model {model}. Mở PowerShell, chạy: "
                f"ollama pull {model}, rồi hỏi lại."
            )
        case OllamaFailed(status=status):
            return f"Ollama báo lỗi khi viết câu trả lời (mã {status}). Hỏi lại sau."
        case OllamaError():
            return "Ollama báo lỗi khi viết câu trả lời (mã 0). Hỏi lại sau."
        case _:
            return _APP_ERROR


def run_answer(job: AnswerJob, *, embedder: Embedder, writer: AnswerWriter) -> None:
    stats = WriteStats(0, 0)
    started = monotonic()
    writing_since = None

    def on_text(piece: str) -> None:
        with _LOCK:
            if (current := _jobs.get(job.id)) and current.state is AnswerState.WRITING:
                _jobs[job.id] = replace(current, text=current.text + piece)

    try:
        job.cancel.check()
        gathered = gather_sources(
            job.question,
            scope=job.scope,
            page_id=job.page_id,
            embedder=embedder,
            limits=job.limits,
        )
        with _LOCK:
            current = _jobs.get(job.id)
            if not current or not current.state.running:
                return
            current = replace(current, context=gathered)
            if not gathered.sources:
                _finish_locked(current, AnswerState.NO_SOURCES)
                return
            current = _jobs[job.id] = replace(current, state=AnswerState.WRITING)
        if not _still_readable(current):  # hidden since the gathering
            return
        job.cancel.check()
        writing_since = monotonic()
        stats = writer.write(
            build_messages(
                job.question, gathered.sources, gathered.facts, page_title=job.page_title
            ),
            on_text=on_text,
            cancel=job.cancel,
        )
        with _LOCK:
            if (current := _jobs.get(job.id)) is not None and current.state.running:
                if any(isinstance(part, str) and part.strip() for part in current.parsed.parts):
                    _finish_locked(current, AnswerState.DONE)
                else:
                    _finish_locked(current, AnswerState.FAILED, NO_TEXT)
    except Exception as error:
        _finish(job.id, AnswerState.FAILED, problem_text(error))
        _LOG.info("Answer worker ended id=%s type=%s", job.id, type(error).__name__)
    finally:
        with _LOCK:
            finished = _jobs.get(job.id)
        if finished is not None:
            ended = monotonic()
            search_ended = writing_since or ended
            _LOG.info(
                "Answer id=%s state=%s sources=%d search_ms=%d write_ms=%d "
                "prompt_tokens=%d answer_tokens=%d",
                job.id,
                finished.state,
                len(finished.sources),
                round((search_ended - started) * 1000),
                round((ended - search_ended) * 1000),
                stats.prompt_tokens,
                stats.answer_tokens,
            )


def _readable(job: AnswerJob) -> bool:
    pages = job.context.fact_pages
    if job.page_id is not None:
        pages = pages | {job.page_id}
    return context_visible(
        job.sources,
        page_ids=pages,
        tag_ids=job.context.tag_ids,
        revisions=job.context.revisions,
    )


def _still_readable(job: AnswerJob) -> bool:
    """Whether the job may show. A running one that may not is ended: nobody could stop it,
    and it would block the next question. Reads the database: never call it under `_LOCK`."""
    if _readable(job):
        return True
    _finish(job.id, AnswerState.STOPPED)
    return False


def get_answer(job_id: UUID) -> AnswerJob:
    with _LOCK:
        job = _jobs.get(job_id)
    if job is None or not _still_readable(job):
        raise AnswerNotFound
    return job


def stop_answer(job_id: UUID) -> AnswerJob:
    while True:
        readable = get_answer(job_id)
        with _LOCK:
            job = _jobs.get(job_id)
            if job is None:
                raise AnswerNotFound
            if job.context is readable.context:
                _finish_locked(job, AnswerState.STOPPED)
                return _jobs[job_id]


def recent_answers() -> list[AnswerJob]:
    with _LOCK:
        jobs = list(reversed(_jobs.values()))
    with transaction.atomic():
        return [job for job in jobs if _still_readable(job)]
