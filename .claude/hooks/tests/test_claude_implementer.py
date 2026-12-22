"""Tests for the guard of Claude Code as the implementer: run it as Claude Code does."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1]
GUARD = HOOKS / "claude_implementer_guard.py"
sys.path.insert(0, str(HOOKS))

import claude_implementer_guard as module  # noqa: E402  (the hooks are no package)

PYTHON = ".venv/Scripts/python.exe"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "copy"
    (folder / "backend").mkdir(parents=True)
    return folder


def guard(
    workspace: Path, tool: str, arguments: object, *, stdin: str | None = None
) -> tuple[str, str]:
    payload = {"tool_name": tool, "tool_input": arguments, "cwd": str(workspace)}
    result = subprocess.run(
        [sys.executable, str(GUARD), str(workspace), str(workspace.parent / "log.jsonl")],
        input=json.dumps(payload) if stdin is None else stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    answer = json.loads(result.stdout)["hookSpecificOutput"]
    return answer["permissionDecision"], answer["permissionDecisionReason"]


@pytest.mark.parametrize(
    "command",
    [
        f"{PYTHON} -m pytest -n 4 backend/apps/film -k 'not slow' --basetemp=.agents/job/tmp",
        f"{PYTHON} -m pytest backend/apps/film 2>&1 | tail -30",
        f"{PYTHON} scripts/check.py --only types",
        f"{PYTHON} backend/manage.py makemigrations sync --settings=config.settings.test",
        ".venv/Scripts/ruff.exe format backend/apps/film && git status",
        "git diff HEAD~1..HEAD -- backend",
        "git log --oneline -5; git show HEAD:backend/manage.py",
        "grep -rn '/admin/' backend | head -20",
        "sed -n 10,40p backend/manage.py",
        "sed -n '5,$p' backend/manage.py",
        "find backend -name '*.py' -newer pyproject.toml",
        "cat backend/a.py\nls backend",
        "rm backend/apps/film/old.py",
        "mkdir -p backend/apps/film/services && mv backend/a.py backend/b.py",
        "ls backend 2>/dev/null || true",
    ],
)
def test_ordinary_commands_are_allowed(workspace: Path, command: str) -> None:
    assert module.command_refusal(command, workspace, workspace) is None


@pytest.mark.parametrize(
    "command",
    [
        # programs that are not on the list, also behind an allowed one
        "curl https://example.com",
        "git status && powershell -c hostname",
        "ls | xargs rm",
        "ls & hostname",
        "bash -c 'ls'",
        "cd .. && ls",
        # free Python, the owner's Python, the whole gate
        f'{PYTHON} -c "print(1)"',
        f"{PYTHON} script.py",
        f"{PYTHON} backend/manage.py shell",
        f"{PYTHON} backend/manage.py migrate",
        f"{PYTHON} scripts/check.py",
        f"{PYTHON} -m pip install x",
        "python -m pytest backend",
        "uv run pytest",
        # git that writes
        "git commit -m x",
        "git push",
        "git checkout backend/a.py",
        "git -C ../other status",
        "git diff --output=x.txt",
        # writing through a reader or the shell
        "echo x > backend/a.py",
        "cat <<'EOF'\nx\nEOF",
        "sed -i s/a/b/ backend/a.py",
        "sed -n 'w out.txt' backend/a.py",
        "sed -n 5p backend/a.py -e 'w out.txt'",
        "find backend -name x -delete",
        "find backend -exec rm {} +",
        "sort -o backend/a.py backend/b.py",
        "rg --pre hostname x backend",
        # outside the copy, by any spelling
        "cat ../secret.txt",
        "cat C:/Windows/win.ini",
        "cat /c/Windows/win.ini",
        "cat ~/.ssh/id",
        "cat $HOME/x",
        "cat `echo x`",
        "ls backend/../../other",
        "grep -f../secret.txt x backend",
        f"{PYTHON} -m pytest --basetemp=C:/temp",
        "cp C:/Windows/win.ini backend/a.txt",
        "mv backend/a.py ../b.py",
        # secrets, Claude's files, whole folders
        "cat .env",
        "rm docs/privacy.md",
        "mv docs backend/docs",
        "cp backend/a.py .claude/settings.json",
        "rm -rf backend",
        "rm --recursive backend",
        # not a readable command
        "",
        "echo 'open",
    ],
)
def test_other_commands_are_refused(workspace: Path, command: str) -> None:
    assert module.command_refusal(command, workspace, workspace) is not None


@pytest.mark.parametrize(
    ("tool", "arguments", "decision"),
    [
        ("Read", {"file_path": "docs/privacy.md"}, "allow"),
        ("Edit", {"file_path": "backend/a.py", "old_string": "a"}, "allow"),
        ("Grep", {"pattern": "../x"}, "allow"),
        ("Glob", {"pattern": "backend/**/*.py"}, "allow"),
        ("Bash", {"command": "git status"}, "allow"),
        ("StructuredOutput", {"status": "blocked"}, "allow"),
        ("Read", {"file_path": "../secret.txt"}, "deny"),
        ("Read", {"file_path": ".env"}, "deny"),
        ("Read", {}, "deny"),
        ("Grep", {"pattern": "x", "path": "C:/Windows"}, "deny"),
        ("Grep", {"pattern": "x", "glob": "../*"}, "deny"),
        ("Glob", {"pattern": "C:/Windows/*"}, "deny"),
        ("Write", {"file_path": "docs/modules/film.md"}, "deny"),
        ("Edit", {"file_path": ".claude/settings.json"}, "deny"),
        ("Bash", {"command": "git status", "run_in_background": True}, "deny"),
        ("Bash", {}, "deny"),
        ("WebFetch", {"url": "https://example.com"}, "deny"),
        ("Agent", {"prompt": "x"}, "deny"),
        ("Read", "not an object", "deny"),
    ],
)
def test_each_tool_through_the_hook(
    workspace: Path, tool: str, arguments: object, decision: str
) -> None:
    assert guard(workspace, tool, arguments)[0] == decision


@pytest.mark.parametrize("stdin", ["", "not json", "{}", "[]"])
def test_an_unreadable_call_is_refused(workspace: Path, stdin: str) -> None:
    assert guard(workspace, "Read", {}, stdin=stdin)[0] == "deny"


# ---------------------------------------------------------------- the report


EDIT: dict[str, object] = {"tool": "Edit", "target": "backend/a.py", "refused": None}
TEST: dict[str, object] = {"tool": "Bash", "target": f"{PYTHON} -m pytest backend", "refused": None}
HELD: dict[str, object] = {"tool": "StructuredOutput", "target": "", "refused": "not done yet"}


def report(
    workspace: Path, calls: list[dict[str, object]], monkeypatch: pytest.MonkeyPatch, *, red: str
) -> str | None:
    log = workspace.parent / "log.jsonl"
    log.write_text("".join(json.dumps(call) + "\n" for call in calls), encoding="utf-8")
    monkeypatch.setattr(module, "failed_checks", lambda _: red)
    return module.report_refusal({"status": "done"}, workspace, log)


def test_done_needs_tests_after_the_last_edit(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "after the last test run" in (report(workspace, [TEST, EDIT], monkeypatch, red="") or "")
    refused: dict[str, object] = {**TEST, "refused": "no"}
    assert report(workspace, [EDIT, refused], monkeypatch, red="") is not None
    assert report(workspace, [EDIT, TEST], monkeypatch, red="") is None
    notes: dict[str, object] = {**EDIT, "target": "backend/locale/x.po"}
    assert report(workspace, [EDIT, TEST, notes], monkeypatch, red="") is None


def test_done_is_held_while_a_check_is_red_but_not_for_ever(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = [EDIT, TEST]
    held = report(workspace, calls, monkeypatch, red="[types]\nerror")
    assert held is not None
    assert "[types]" in held
    calls += [HELD] * module.MAX_HELD_REPORTS
    assert report(workspace, calls, monkeypatch, red="[types]\nerror") is None


def test_a_blocked_report_always_goes_through(workspace: Path) -> None:
    log = workspace.parent / "log.jsonl"
    log.write_text(json.dumps(EDIT) + "\n", encoding="utf-8")
    assert module.report_refusal({"status": "blocked"}, workspace, log) is None
