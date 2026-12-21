import os
import re
import subprocess
import sys
from collections.abc import Callable
from io import StringIO
from json import dumps, loads
from pathlib import Path
from socket import socket
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.test import override_settings

from apps.assistant.adapters import Cancel, ChatMessage, WriteStats
from apps.assistant.tests.entries import NOW, PRIVATE, STORY, entry
from apps.assistant.tests.ollama import ollama_stub
from apps.assistant.tests.test_retrieval import scan
from apps.vault import services
from shared.privacy import Sensitivity

pytestmark = pytest.mark.django_db


def test_command_help_uses_utf8_when_redirected() -> None:
    manage = Path(__file__).resolve().parents[3] / "manage.py"
    process = subprocess.run(
        [
            sys.executable,
            str(manage),
            "assistant_eval",
            "--help",
            "--settings=config.settings.test",
        ],
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
        capture_output=True,
        encoding="utf-8",
        check=False,
    )

    assert process.returncode == 0, process.stderr
    assert "Đánh giá trợ lý" in process.stdout


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    vault = tmp_path / "vault"
    scan(vault, {"CORE/Cloud.md": "Cloud"})
    entry(STORY, "Cloud CANARY-PRIVATE", review="Cloud secret", nsfw=True)
    data = tmp_path / "data"
    report_dir = data / "eval"
    report_dir.mkdir(parents=True)
    file = report_dir / "questions.json"
    file.write_text(
        dumps(
            {
                "questions": [
                    {
                        "id": "q1",
                        "kind": "fact",
                        "question": "Cloud?",
                        "expect": ["CORE/Cloud.md"],
                        "words": ["Answer"],
                    },
                    {"id": "q2", "kind": "not_found", "question": "An absent fact?"},
                ]
            }
        ),
        encoding="utf-8",
    )
    return vault, data, file


def _reports(file: Path, label: str) -> tuple[dict[str, Any], str, Path]:
    [json_path] = [path for path in file.parent.glob("*.json") if path != file]
    assert re.fullmatch(rf"\d{{8}}-\d{{6}}-{re.escape(label)}\.json", json_path.name)
    markdown = json_path.with_suffix(".md")
    return (
        loads(json_path.read_text(encoding="utf-8")),
        markdown.read_text(encoding="utf-8"),
        markdown,
    )


def test_command_walkthrough_writes_both_reports_without_private_text(tmp_path: Path) -> None:
    vault, data, file = _fixture(tmp_path)
    stdout, stderr = StringIO(), StringIO()
    with (
        ollama_stub() as (url, requests),
        override_settings(
            DATA_DIR=data,
            IDEAVERSE_DIR=vault,
            OLLAMA_URL=url,
            ANSWER_MODEL="cite",
            EMBED_MODEL="fixture/embed:1",
        ),
    ):
        call_command("assistant_eval", str(file), stdout=stdout, stderr=stderr)

    report, markdown, path = _reports(file, "cite-fixture-embed-1")
    assert stdout.getvalue().splitlines() == [
        "Ideaverse: 1 trang, không có gì thay đổi. 0 liên kết hỏng, 0 trang có vấn đề.",
        "Tính vector (fixture/embed:1): 1 đoạn cần tính.",
        "Đã tính 1 đoạn.",
        "[1/2] q1 Xong sau 0 giây · đạt",
        "[2/2] q2 Xong sau 0 giây · chưa đạt",
        f"Đạt 1/2 câu · nguồn đúng 100% · trung vị 0 giây · lâu nhất 0 giây. Báo cáo: {path}",
    ]
    assert stderr.getvalue() == ""
    assert report["meta"]["file"] == file.name
    assert report["meta"]["answer_model"] == "cite"
    assert report["summary"]["passes"] == 1
    assert [row["id"] for row in report["results"]] == ["q1", "q2"]
    first = report["results"][0]
    assert first["sources"] == [
        {"number": 1, "title": "Cloud", "location": "Ideaverse / CORE", "expected": True}
    ]
    assert first["state"] == "done"
    assert first["text"].endswith("Another [1].")
    assert "Cloud?" in markdown
    assert "An absent fact?" in markdown
    assert "Cloud" in markdown
    assert "Another [1]." in markdown
    assert "CANARY-PRIVATE" not in str(report) + markdown + stdout.getvalue() + str(requests)


def test_eval_command_embeds_index_without_options_and_questions_on_cpu(tmp_path: Path) -> None:
    vault, data, file = _fixture(tmp_path)
    with (
        ollama_stub() as (url, requests),
        override_settings(DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL=url),
    ):
        call_command("assistant_eval", str(file), "--sources-only", stdout=StringIO())

    embeds = [body for path, body in requests if path == "/api/embed"]
    assert len(embeds) == 3
    index_body, *question_bodies = embeds
    assert isinstance(index_body, dict)
    assert "options" not in index_body
    for body in question_bodies:
        assert isinstance(body, dict)
        assert body["options"] == {"num_gpu": 0}


def test_sources_only_and_only_ids(tmp_path: Path) -> None:
    vault, data, file = _fixture(tmp_path)
    stdout = StringIO()
    with (
        ollama_stub() as (url, requests),
        override_settings(
            DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL=url, ANSWER_MODEL="missing"
        ),
    ):
        call_command("assistant_eval", str(file), "--sources-only", "--only", "q1", stdout=stdout)

    report, _, path = _reports(file, "sources-bge-m3")
    assert stdout.getvalue().splitlines()[-2:] == [
        "[1/1] q1 nguồn đúng 100%",
        f"Nguồn đúng 100% · MRR 1.00 · Báo cáo: {path}",
    ]
    assert {endpoint for endpoint, _ in requests} == {"/api/embed"}
    assert report["meta"]["sources_only"] is True
    [result] = report["results"]
    assert result["id"] == "q1"
    assert result["state"] is None


def test_prompt_file_reaches_the_writer(tmp_path: Path) -> None:
    vault, data, file = _fixture(tmp_path)
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Chỉ dùng fixture.\n", encoding="utf-8")
    with (
        ollama_stub() as (url, requests),
        override_settings(DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL=url, ANSWER_MODEL="cite"),
    ):
        call_command("assistant_eval", str(file), "--system-prompt", str(prompt), "--only", "q1")

    [chat] = [body for endpoint, body in requests if endpoint == "/api/chat"]
    assert isinstance(chat, dict)
    assert chat["messages"][0] == {"role": "system", "content": "Chỉ dùng fixture.\n"}
    report, _, _ = _reports(file, "cite-bge-m3")
    assert report["meta"]["system_prompt"] == prompt.name


@pytest.mark.parametrize("hide_while_writing", [False, True])
def test_scores_and_reports_recheck_visibility_before_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hide_while_writing: bool
) -> None:
    from apps.assistant.management.commands import assistant_eval

    vault, data, file = _fixture(tmp_path)
    story = entry(STORY, "Cloud CANARY-PRIVATE later", review="Cloud body")
    stdout = StringIO()
    file.write_text(
        dumps(
            {
                "questions": [
                    {
                        "id": "q1",
                        "kind": "fact",
                        "scope": STORY,
                        "question": "Cloud?",
                        "expect": ["entry:Cloud CANARY-PRIVATE later"],
                    },
                    {
                        "id": "q2",
                        "kind": "fact",
                        "scope": "pages",
                        "question": "Cloud?",
                        "expect": ["CORE/Cloud.md"],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    class Writer:
        def write(
            self, messages: list[ChatMessage], *, on_text: Callable[[str], None], cancel: Cancel
        ) -> WriteStats:
            prompt = messages[-1].content
            uses_story = "CANARY-PRIVATE later" in prompt
            if uses_story == hide_while_writing:
                services.set_sensitivity(
                    story.pk, override=Sensitivity.PRIVATE, nsfw=False, mode=PRIVATE, now=NOW
                )
            on_text("Cloud CANARY-PRIVATE later [1]." if uses_story else "Cloud [1].")
            return WriteStats(1, 1)

    monkeypatch.setattr(assistant_eval, "default_writer", Writer)
    with (
        ollama_stub() as (url, _),
        override_settings(DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL=url),
    ):
        call_command("assistant_eval", str(file), stdout=stdout)

    report, markdown, _ = _reports(file, "qwen3.5-4b-bge-m3")
    first, second = report["results"]
    assert first["state"] == "failed"
    assert first["sources"] == []
    assert first["text"] is None
    assert second["state"] == "done"
    [progress] = [line for line in stdout.getvalue().splitlines() if line.startswith("[1/2] q1 ")]
    assert progress.endswith(" · chưa đạt" if hide_while_writing else " · đạt")
    assert "CANARY-PRIVATE" not in str(report) + markdown + stdout.getvalue()


def test_visibility_database_error_aborts_before_writing_either_report(tmp_path: Path) -> None:
    vault, data, file = _fixture(tmp_path)
    checks = 0

    with ollama_stub() as (url, requests):

        def fail_visibility_query(
            execute: Callable[..., Any], sql: str, params: object, many: bool, context: object
        ) -> Any:
            nonlocal checks
            if sql.startswith('SELECT COUNT(*) AS "__count" FROM "reader_page"') and any(
                path == "/api/chat" for path, _ in requests
            ):
                checks += 1
                if checks == 2:
                    raise OperationalError("database is locked")
            return execute(sql, params, many, context)

        with (
            override_settings(
                DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL=url, ANSWER_MODEL="cite"
            ),
            connection.execute_wrapper(fail_visibility_query),
            pytest.raises(OperationalError, match="database is locked"),
        ):
            call_command("assistant_eval", str(file), "--only", "q1")

    assert checks == 2
    assert list(file.parent.iterdir()) == [file]


def test_command_scans_a_fresh_vault_before_loading_a_page_question(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    core = vault / "CORE"
    core.mkdir(parents=True)
    (core / "Cloud.md").write_text("Cloud", encoding="utf-8")
    data = tmp_path / "data"
    report_dir = data / "eval"
    report_dir.mkdir(parents=True)
    file = report_dir / "questions.json"
    file.write_text(
        dumps(
            {
                "questions": [
                    {
                        "id": "q1",
                        "kind": "page",
                        "page": "CORE/Cloud.md",
                        "question": "Where is this character?",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    stdout = StringIO()

    with (
        ollama_stub() as (url, _),
        override_settings(DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL=url, ANSWER_MODEL="cite"),
    ):
        call_command("assistant_eval", str(file), stdout=stdout)

    report, _, _ = _reports(file, "cite-bge-m3")
    [result] = report["results"]
    assert result["id"] == "q1"
    assert result["state"] == "done"
    assert stdout.getvalue().splitlines()[0].startswith("Ideaverse: 1 trang")


def test_unknown_page_stops_after_scan_and_lists_problems(tmp_path: Path) -> None:
    vault, data, file = _fixture(tmp_path)
    file.write_text(
        dumps(
            {
                "questions": [
                    {
                        "id": "q07",
                        "kind": "fact",
                        "question": "Mây?",
                        "expect": ["CORE/B.md", "CORE/C.md"],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    output = StringIO()
    with (
        override_settings(DATA_DIR=data, IDEAVERSE_DIR=vault),
        pytest.raises(CommandError) as caught,
    ):
        call_command("assistant_eval", str(file), stdout=output, stderr=output)

    assert caught.value.returncode == 1
    assert str(caught.value) == "Không chạy câu nào. Sửa file câu hỏi rồi chạy lại."
    assert output.getvalue().splitlines() == [
        "Ideaverse: 1 trang, không có gì thay đổi. 0 liên kết hỏng, 0 trang có vấn đề.",
        "Câu q07: không thấy trang CORE/B.md.",
        "Câu q07: không thấy trang CORE/C.md.",
    ]
    assert list(file.parent.iterdir()) == [file]


@pytest.mark.parametrize(
    "kind", ["bad_json", "missing_file", "missing_prompt", "unavailable", "missing_model"]
)
def test_errors_stop_without_a_report(tmp_path: Path, kind: str) -> None:
    vault, data, file = _fixture(tmp_path)
    actual_file = file
    args = []
    stderr = StringIO()
    with socket() as unavailable, ollama_stub() as (url, _):
        unavailable.bind(("127.0.0.1", 0))
        model = "bge-m3"
        if kind == "bad_json":
            file.write_text('{\n"questions": }', encoding="utf-8")
            message = "Không chạy câu nào. Sửa file câu hỏi rồi chạy lại."
        elif kind == "missing_file":
            actual_file = file.with_name("missing.json")
            message = f"Không thấy file câu hỏi: {actual_file}."
        elif kind == "missing_prompt":
            prompt = tmp_path / "missing.txt"
            args.extend(["--system-prompt", str(prompt)])
            message = f"Không thấy file prompt: {prompt}."
        elif kind == "unavailable":
            url = f"http://127.0.0.1:{unavailable.getsockname()[1]}"
            message = f"Không kết nối được Ollama ở {url}. Mở Ollama rồi chạy lại."
        else:
            model = "missing"
            message = (
                "Ollama chưa có model missing. Mở PowerShell, chạy: "
                "ollama pull missing, rồi chạy lại."
            )
        with (
            override_settings(
                DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL=url, EMBED_MODEL=model
            ),
            pytest.raises(CommandError) as caught,
        ):
            call_command("assistant_eval", str(actual_file), *args, stderr=stderr)

    assert caught.value.returncode == 1
    assert str(caught.value) == message
    if kind == "bad_json":
        assert stderr.getvalue() == "File câu hỏi không phải JSON hợp lệ (dòng 2, cột 14).\n"
    assert list(file.parent.iterdir()) == [file]


def test_busy_ollama_stops_evaluation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.assistant import adapters
    from apps.assistant.management.commands import assistant_eval

    vault, data, file = _fixture(tmp_path)

    class Busy:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            raise adapters.OllamaBusy

    monkeypatch.setattr(assistant_eval, "default_embedder", Busy)
    with (
        override_settings(DATA_DIR=data, IDEAVERSE_DIR=vault, OLLAMA_URL="http://127.0.0.1:11434"),
        pytest.raises(CommandError) as caught,
    ):
        call_command("assistant_eval", str(file))
    assert str(caught.value) == (
        "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Chạy lại sau ít phút."
    )
    assert list(file.parent.iterdir()) == [file]


@pytest.mark.parametrize("suffix", [".", "eval/subdir"])
def test_eval_refuses_the_real_data_directory_under_dev_settings(
    tmp_path: Path, suffix: str
) -> None:
    with (
        override_settings(
            DATA_DIR=tmp_path / suffix,
            REAL_DATA_DIR=tmp_path,
            SETTINGS_MODULE="config.settings.dev",
        ),
        pytest.raises(CommandError, match=r"Chạy đánh giá với cấu hình phát triển của app\."),
    ):
        call_command("assistant_eval", str(tmp_path / "missing.json"))
