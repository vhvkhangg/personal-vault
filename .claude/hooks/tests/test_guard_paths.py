"""Tests for the guard_paths hook: run it as Claude Code does (JSON on stdin)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "guard_paths.py"
PROJECT = Path(__file__).resolve().parents[3]


def decision(tool: str, tool_input: dict[str, str], tmp_home: Path) -> str | None:
    env = {
        **os.environ,
        "CLAUDE_PROJECT_DIR": str(PROJECT),
        "USERPROFILE": str(tmp_home),
        "LOCALAPPDATA": str(tmp_home / "AppData" / "Local"),
        "IDEAVERSE_PATH": str(tmp_home / "Downloads" / "Ideaverse"),
    }
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input})
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    if not result.stdout:
        return None
    return str(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"])


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "Users" / "someone"


def test_write_into_ideaverse_is_denied(home: Path) -> None:
    target = home / "Downloads" / "Ideaverse" / "CORE" / "note.md"
    assert decision("Write", {"file_path": str(target)}, home) == "deny"


def test_edit_in_app_data_dir_is_denied(home: Path) -> None:
    target = home / "AppData" / "Local" / "PersonalVault" / "vault.sqlite3"
    assert decision("Edit", {"file_path": str(target)}, home) == "deny"


def test_git_bash_style_path_is_normalised(home: Path) -> None:
    drive, rest = str(home / "Downloads" / "Ideaverse" / "x.md").split(":", 1)
    bash_path = f"/{drive.lower()}{rest.replace(os.sep, '/')}"
    assert decision("Write", {"file_path": bash_path}, home) == "deny"


def test_env_file_write_is_denied(home: Path) -> None:
    assert decision("Write", {"file_path": str(PROJECT / ".env")}, home) == "deny"
    assert decision("Write", {"file_path": str(PROJECT / ".env.local")}, home) == "deny"


def test_env_example_and_normal_files_are_allowed(home: Path) -> None:
    assert decision("Write", {"file_path": str(PROJECT / ".env.example")}, home) is None
    assert decision("Edit", {"file_path": str(PROJECT / "README.md")}, home) is None


@pytest.mark.parametrize("command", ["cat .env", "type .env", "Get-Content ./.env.local"])
def test_shell_access_to_env_is_denied(home: Path, command: str) -> None:
    assert decision("Bash", {"command": command}, home) == "deny"


@pytest.mark.parametrize("command", ["cat .env.example", "git status --short 2>&1"])
def test_harmless_shell_commands_are_allowed(home: Path, command: str) -> None:
    assert decision("Bash", {"command": command}, home) is None


@pytest.mark.parametrize(
    "command",
    [
        "git push --force",
        "git push origin main --force",
        "git push -f origin main",
        "git push origin +main",
        "git push --force-with-lease",
        "git reset --hard HEAD~1",
    ],
)
def test_history_rewrites_are_denied(home: Path, command: str) -> None:
    assert decision("Bash", {"command": command}, home) == "deny"


@pytest.mark.parametrize("command", ["git push origin main", "git reset --soft HEAD~1"])
def test_normal_git_is_allowed(home: Path, command: str) -> None:
    assert decision("Bash", {"command": command}, home) is None


def test_shell_write_into_ideaverse_is_denied(home: Path) -> None:
    target = home / "Downloads" / "Ideaverse" / "x.md"
    assert decision("Bash", {"command": f'rm -f "{target}"'}, home) == "deny"
    assert decision("PowerShell", {"command": f'Set-Content "{target}" hi'}, home) == "deny"


def test_shell_read_of_ideaverse_is_allowed(home: Path) -> None:
    target = home / "Downloads" / "Ideaverse"
    assert decision("Bash", {"command": f'ls "{target}" 2>/dev/null'}, home) is None
    assert decision("PowerShell", {"command": f'Get-ChildItem "{target}"'}, home) is None
