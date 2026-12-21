"""Run the assistant evaluation set against a local development index."""

import re
import sys
from io import TextIOWrapper
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.assistant import evaluation, vectors
from apps.assistant.adapters import (
    AnswerModelMissing,
    EmbedModelMissing,
    OllamaBusy,
    OllamaError,
    OllamaFailed,
    OllamaNotConfigured,
    OllamaUnavailable,
    default_embedder,
    default_writer,
    query_embedder,
)
from apps.assistant.prompts import SYSTEM_PROMPT
from apps.assistant.selectors import index_counts
from apps.reader.services import ReaderError, scan_ideaverse
from shared.clock import SystemClock
from shared.privacy import PrivacyMode

_STOP = "Không chạy câu nào. Sửa file câu hỏi rồi chạy lại."
_CLOCK = SystemClock()


def _ollama_message(error: OllamaError) -> str:
    match error:
        case OllamaNotConfigured():
            return vectors.NOT_CONFIGURED
        case OllamaBusy():
            return "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Chạy lại sau ít phút."
        case OllamaUnavailable():
            return f"Không kết nối được Ollama ở {settings.OLLAMA_URL}. Mở Ollama rồi chạy lại."
        case EmbedModelMissing() | AnswerModelMissing():
            model = (
                settings.EMBED_MODEL
                if isinstance(error, EmbedModelMissing)
                else settings.ANSWER_MODEL
            )
            return (
                f"Ollama chưa có model {model}. Mở PowerShell, chạy: "
                f"ollama pull {model}, rồi chạy lại."
            )
        case _:
            status = error.status if isinstance(error, OllamaFailed) else 0
            return evaluation.vector_problem_text(status)


def _read_text(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise CommandError(f"Không thấy file {label}: {path}.") from None
    except OSError, UnicodeError:
        raise CommandError(f"Không đọc được file {label} ở dạng UTF-8: {path}.") from None


def _report_dir() -> Path:
    data = Path(settings.DATA_DIR).resolve()
    folder = (data / "eval").resolve()
    if not folder.is_relative_to(data) or folder.is_relative_to(
        Path(settings.BACKEND_DIR).parent.resolve()
    ):
        raise CommandError(
            "Thư mục báo cáo đánh giá cần nằm trong thư mục dữ liệu phát triển, ngoài repo."
        )
    return folder


def _write_reports(folder: Path, name: str, json_text: str, markdown: str) -> Path:
    created: list[Path] = []
    markdown_path = folder / f"{name}.md"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for path, text in ((folder / f"{name}.json", json_text), (markdown_path, markdown)):
            with path.open("x", encoding="utf-8") as output:
                created.append(path)
                output.write(text)
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        raise CommandError(f"Không ghi được báo cáo đánh giá trong {folder}.") from None
    return markdown_path


class Command(BaseCommand):
    help = "Đánh giá trợ lý bằng file câu hỏi JSON và lưu báo cáo trên máy này."

    def run_from_argv(self, argv: list[str]) -> None:
        # Argparse writes help before handle(), and Windows pipes can default to ANSI.
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, TextIOWrapper):
                stream.reconfigure(encoding="utf-8")
        super().run_from_argv(argv)

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("file", type=Path, help="Đường dẫn tới file câu hỏi JSON.")
        parser.add_argument(
            "--sources-only", action="store_true", help="Chỉ tìm nguồn, không viết câu trả lời."
        )
        parser.add_argument("--system-prompt", type=Path, help="Dùng nội dung của file prompt này.")
        parser.add_argument(
            "--only", help="Chỉ chạy các ID đã chọn, ngăn cách bằng dấu phẩy. Ví dụ: q01,q05."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        is_production = settings.SETTINGS_MODULE == "config.settings.prod"
        real_data_dir = Path(settings.REAL_DATA_DIR).resolve()
        if is_production or Path(settings.DATA_DIR).resolve().is_relative_to(real_data_dir):
            raise CommandError("Chạy đánh giá với cấu hình phát triển của app.")
        started = _CLOCK.now().astimezone()
        file = Path(options["file"])
        sources_only = options["sources_only"]
        prompt_value = options["system_prompt"]
        prompt = Path(prompt_value) if prompt_value is not None else None
        text = _read_text(file, "câu hỏi")
        system = _read_text(prompt, "prompt") if prompt is not None else SYSTEM_PROMPT
        folder = _report_dir()

        try:
            with vectors.defer_vectors():
                scan_message = scan_ideaverse(now=_CLOCK.now())
        except ReaderError as error:
            raise CommandError(error.message) from None
        self.stdout.write(scan_message)
        try:
            questions = evaluation.select(evaluation.load_questions(text), options["only"])
        except evaluation.QuestionFileError as error:
            for problem in error.problems:
                self.stderr.write(problem)
            raise CommandError(_STOP) from None

        embed_model, answer_model = settings.EMBED_MODEL, settings.ANSWER_MODEL
        pending = index_counts(mode=PrivacyMode.PUBLIC)
        self.stdout.write(
            f"Tính vector ({embed_model}): {pending.chunks - pending.with_vector} đoạn cần tính."
        )
        results = []
        try:
            if settings.OLLAMA_URL is None:
                raise OllamaNotConfigured
            computed = vectors.embed_now(embedder=default_embedder())
            self.stdout.write(f"Đã tính {computed} đoạn.")
            embedder = query_embedder()
            writer = None if sources_only else default_writer()
            for n, question in enumerate(questions, 1):
                result = evaluation.run_question(
                    question, embedder=embedder, writer=writer, system=system
                )
                # The live score is also PUBLIC output, so emit it in the checked snapshot.
                with transaction.atomic():
                    result = evaluation.check_visibility(result)
                    self.stdout.write(
                        evaluation.question_line(
                            n, len(questions), result, sources_only=sources_only
                        )
                    )
                results.append(result)
        except OllamaError as error:
            raise CommandError(_ollama_message(error)) from None

        meta = {
            "started": started.isoformat(),
            "file": file.name,
            "embed_model": embed_model,
            "answer_model": answer_model,
            "sources_only": sources_only,
            "system_prompt": prompt.name if prompt is not None else None,
        }
        label = f"sources-{embed_model}" if sources_only else f"{answer_model}-{embed_model}"
        label = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", label)
        # BEGIN IMMEDIATE keeps visibility stable from the final checks to publication.
        with transaction.atomic():
            results = [evaluation.check_visibility(result) for result in results]
            overall = evaluation.summary(results)
            path = _write_reports(
                folder,
                f"{started:%Y%m%d-%H%M%S}-{label}",
                evaluation.report_json(meta, results, overall),
                evaluation.report_markdown(meta, results, overall),
            )
            self.stdout.write(
                evaluation.summary_line(overall, str(path), sources_only=sources_only)
            )
