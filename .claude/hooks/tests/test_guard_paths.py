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


class Guard:
    """Runs the hook with a fake home so no real path is involved."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.local = home / "AppData" / "Local"
        self.ideaverse = home / "Downloads" / "Ideaverse"
        self.data = self.local / "PersonalVault"
        self.sync = home / "Drive" / "PersonalVault"

    def __call__(
        self,
        tool: str,
        tool_input: dict[str, str] | str,
        *,
        codex: bool = False,
        cwd: Path | None = None,
    ) -> str | None:
        # The app keeps the chosen sync folder in this file of the data dir.
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "sync-folder.txt").write_text(f"{self.sync}\n", encoding="utf-8")
        env = {
            **os.environ,
            "CLAUDE_PROJECT_DIR": str(PROJECT),
            "USERPROFILE": str(self.home),
            "HOME": str(self.home),
            "LOCALAPPDATA": str(self.local),
            "IDEAVERSE_PATH": str(self.ideaverse),
            "PV_DATA_DIR": str(self.data),
        }
        message: dict[str, object] = {"tool_name": tool, "tool_input": tool_input}
        if cwd is not None:
            message["cwd"] = str(cwd)
        payload = tool_input if isinstance(tool_input, str) else json.dumps(message)
        result = subprocess.run(
            [sys.executable, str(HOOK), *(["--codex"] if codex else [])],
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
def guard(tmp_path: Path) -> Guard:
    return Guard(tmp_path / "Users" / "someone")


def bash_style(path: Path) -> str:
    drive, rest = str(path).split(":", 1)
    return f"/{drive.lower()}{rest.replace(os.sep, '/')}"


# --- file tools ---------------------------------------------------------------


def test_writes_into_protected_dirs_are_denied(guard: Guard) -> None:
    assert guard("Write", {"file_path": str(guard.ideaverse / "CORE" / "a.md")}) == "deny"
    assert guard("Edit", {"file_path": str(guard.data / "vault.sqlite3")}) == "deny"
    assert guard("Write", {"file_path": bash_style(guard.ideaverse / "x.md")}) == "deny"


def test_the_real_sync_folder_is_guarded_like_the_data_dir(guard: Guard) -> None:
    bundle = guard.sync / "PV-Sync" / "desktop-000001.age"
    assert guard("Write", {"file_path": str(bundle)}) == "deny"
    assert guard("Read", {"file_path": str(bundle)}) == "ask"
    assert guard("Glob", {"pattern": "*", "path": str(guard.sync.parent)}) == "ask"
    assert guard("Bash", {"command": f"rm {bash_style(bundle)}"}) == "deny"
    assert guard("Bash", {"command": f"ls {bash_style(guard.sync)}"}) == "ask"


def test_a_sync_folder_with_a_space_is_guarded_in_git_bash_spelling(tmp_path: Path) -> None:
    guard = Guard(tmp_path / "Users" / "someone")
    guard.sync = tmp_path / "My Drive" / "PersonalVault"
    escaped = bash_style(guard.sync / "PV-Sync").replace(" ", "\\ ")
    assert guard("Bash", {"command": f"rm {escaped}/desktop-000001.age"}) == "deny"
    assert guard("Bash", {"command": f"ls {escaped}"}) == "ask"
    assert guard("Bash", {"command": f'ls "{bash_style(guard.sync)}"'}) == "ask"


KEY_FILE = "PV-Chia-khoa-20261222-AAAAAAAA.txt"


def test_a_real_key_file_is_never_read(guard: Guard) -> None:
    key = guard.sync / KEY_FILE
    assert guard("Read", {"file_path": str(key)}) == "deny"
    assert guard("Grep", {"pattern": "pv1", "path": str(key)}) == "deny"
    assert guard("Grep", {"pattern": "x", "path": str(guard.sync), "glob": "PV-Chia*"}) == "deny"
    assert guard("Bash", {"command": f"cat {bash_style(key)}"}) == "deny"
    assert guard("Bash", {"command": f"cat {bash_style(guard.sync)}/PV-Chia-khoa*"}) == "deny"


@pytest.mark.parametrize("drive", ["My Drive", "Drive của tôi"])
def test_a_key_file_in_google_drive_is_guarded_before_sync_is_on(guard: Guard, drive: str) -> None:
    key = f"G:\\{drive}\\PersonalVault\\{KEY_FILE}"
    assert guard("Read", {"file_path": key}) == "deny"
    assert guard("PowerShell", {"command": f"Get-Content '{key}'"}) == "deny"


def test_key_files_of_development_and_their_name_in_searches_are_allowed(guard: Guard) -> None:
    dev = guard.local / "PersonalVault-dev" / "sync-folder" / KEY_FILE
    assert guard("Read", {"file_path": str(dev)}) is None
    assert guard("Bash", {"command": "grep -rn PV-Chia-khoa docs backend"}) is None


@pytest.mark.parametrize(
    "command",
    [
        "uv run python -c \"import keyring; keyring.get_password('PersonalVault', 'x')\"",
        "uv run python - <<'EOF'\nimport keyring\nprint(keyring.get_password(\n"
        "    'PersonalVault', 'sync-passphrase'))\nEOF",
        "cmdkey /list:PersonalVault",
    ],
)
def test_reading_the_real_passphrase_is_denied(guard: Guard, command: str) -> None:
    assert guard("Bash", {"command": command}) == "deny"


def test_the_development_key_entry_and_plain_searches_are_allowed(guard: Guard) -> None:
    dev = "uv run python -c \"import keyring; keyring.get_password('PersonalVault-dev', 'x')\""
    assert guard("Bash", {"command": dev}) is None
    assert guard("Bash", {"command": "grep -rn keyring backend | grep PersonalVault"}) is None


def test_dot_dot_segments_are_resolved(guard: Guard) -> None:
    sneaky = guard.ideaverse.parent / "elsewhere" / ".." / "Ideaverse" / "x.md"
    assert guard("Write", {"file_path": str(sneaky)}) == "deny"


def test_env_variable_spelling_is_expanded(guard: Guard) -> None:
    assert guard("Write", {"file_path": "%LOCALAPPDATA%\\PersonalVault\\x"}) == "deny"


def test_dev_data_dir_is_not_protected(guard: Guard) -> None:
    dev = guard.local / "PersonalVault-dev" / "vault.sqlite3"
    assert guard("Write", {"file_path": str(dev)}) is None


def test_env_files_are_denied_and_example_allowed(guard: Guard) -> None:
    assert guard("Write", {"file_path": str(PROJECT / ".env")}) == "deny"
    assert guard("Write", {"file_path": str(PROJECT / ".env.local")}) == "deny"
    assert guard("Read", {"file_path": str(PROJECT / ".env")}) == "deny"
    assert guard("Write", {"file_path": str(PROJECT / ".env.example")}) is None


def test_harness_files_ask_before_editing(guard: Guard) -> None:
    assert guard("Edit", {"file_path": str(HOOK)}) == "ask"
    assert guard("Edit", {"file_path": str(PROJECT / ".claude" / "settings.json")}) == "ask"
    assert guard("Write", {"file_path": str(PROJECT / ".mcp.json")}) == "ask"
    assert guard("Edit", {"file_path": str(PROJECT / ".claude" / "rules" / "docs.md")}) is None


def test_committed_migration_asks_and_new_file_is_allowed(guard: Guard) -> None:
    committed = PROJECT / "backend" / "apps" / "vault" / "migrations" / "0001_initial.py"
    new = PROJECT / "backend" / "apps" / "vault" / "migrations" / "9999_not_committed.py"
    assert guard("Edit", {"file_path": str(committed)}) == "ask"
    assert guard("Write", {"file_path": str(new)}) is None


def test_reading_real_data_asks_and_ideaverse_read_is_allowed(guard: Guard) -> None:
    assert guard("Read", {"file_path": str(guard.data / "vault.sqlite3")}) == "ask"
    assert guard("Grep", {"pattern": "x", "path": str(guard.data)}) == "ask"
    assert guard("Read", {"file_path": str(guard.ideaverse / "CORE" / "a.md")}) is None


# --- shell tools --------------------------------------------------------------


@pytest.mark.parametrize("command", ["cat .env", "type .env", "Get-Content ./.env.local"])
def test_shell_access_to_env_is_denied(guard: Guard, command: str) -> None:
    assert guard("Bash", {"command": command}) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push --force",
        "git push origin main --force",
        "git push -f origin main",
        "git push -fu origin main",
        "git push origin +main",
        "git push --force-with-lease",
        "git push origin --delete main",
        "git push --mirror",
        "git reset --hard HEAD~1",
        "git push origin :main",
        "git push --prune origin 'refs/heads/*:refs/heads/*'",
    ],
)
def test_history_rewrites_are_denied(guard: Guard, command: str) -> None:
    assert guard("Bash", {"command": command}) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "uv run python backend/manage.py flush --no-input --settings=config.settings.prod",
        "DJANGO_SETTINGS_MODULE=config.settings.prod uv run python backend/manage.py shell",
        "cmd /c scripts\\start.cmd",
        "uv run waitress-serve config.wsgi:application",
        'uv run python -c "import config.wsgi"',
        ".\\scripts\\start",
        "cmd /c scripts\\restore.cmd",
    ],
)
def test_running_against_real_data_is_denied(guard: Guard, command: str) -> None:
    assert guard("Bash", {"command": command}) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf ../Ideaverse/CORE",
        "rm -f ~/Downloads/Ideaverse/x.md",
        "Remove-Item -Recurse $env:LOCALAPPDATA\\PersonalVault",
        "del %LOCALAPPDATA%\\PersonalVault\\vault.sqlite3",
        "uv run python -c \"open(r'%LOCALAPPDATA%/PersonalVault/a', 'w')\"",
    ],
)
def test_shell_writes_to_protected_dirs_are_denied(guard: Guard, command: str) -> None:
    assert guard("Bash", {"command": command}) == "deny"


def test_shell_writes_with_absolute_paths_are_denied(guard: Guard) -> None:
    target = guard.ideaverse / "x.md"
    assert guard("Bash", {"command": f'rm -f "{bash_style(target)}"'}) == "deny"
    assert guard("PowerShell", {"command": f'Set-Content "{target}" hi'}) == "deny"


def test_shell_reads_of_real_data_ask(guard: Guard) -> None:
    command = f'sqlite3 "{guard.data / "vault.sqlite3"}" ".tables"'
    assert guard("Bash", {"command": command}) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "cat .env.example",
        "git status --short 2>&1",
        "git push origin main",
        "git push -u origin main",
        "git reset --soft HEAD~1",
        "ls ~/Downloads/Ideaverse 2>/dev/null",
        "Get-ChildItem $env:LOCALAPPDATA\\PersonalVault-dev",
        "uv run python backend/manage.py migrate",
        "uv run python backend/manage.py makemigrations",
        "uv run pytest",
        "git add scripts/start.cmd",
        "git diff -- scripts/start.cmd",
        "cmd /c scripts\\try.cmd",  # the real launcher, on data of its own
        "rg config.settings.prod docs",
        "git add backend/apps/reader/ideaverse.py",
        "mkdir backend/apps/reader/tests/fixtures/ideaverse",
        "git -C ../Ideaverse log --oneline -5",
    ],
)
def test_ordinary_commands_are_allowed(guard: Guard, command: str) -> None:
    assert guard("Bash", {"command": command}) is None


@pytest.mark.parametrize(
    "message",
    [
        "env: read PV_DATA_DIR from DOTENV",
        "guard: deny git push --force variants",
        "reader: list Ideaverse folders; tidy | sort",
        "docs: data lives in %LOCALAPPDATA%\\PersonalVault",
        "harness: never run start.cmd or config.settings.prod",
    ],
)
def test_commit_messages_are_not_inspected(guard: Guard, message: str) -> None:
    message = message.replace("DOTENV", ".env")
    assert guard("Bash", {"command": f'git add -A && git commit -m "{message}"'}) is None
    heredoc = f"git commit -q -F - <<'EOF'\n{message}\nEOF\ngit log --oneline -1"
    assert guard("Bash", {"command": heredoc}) is None


def test_git_writes_into_ideaverse_and_secrets_are_denied(guard: Guard) -> None:
    assert guard("Bash", {"command": "git -C ../Ideaverse commit -am x"}) == "deny"
    assert guard("Bash", {"command": "git add -f .env"}) == "deny"


def test_glob_with_an_absolute_pattern_is_checked(guard: Guard) -> None:
    pattern = f"{guard.data.as_posix()}/**"
    assert guard("Glob", {"pattern": pattern}) == "ask"
    assert guard("Grep", {"pattern": "PersonalVault", "path": str(PROJECT)}) is None


def test_settings_route_every_guarded_tool_to_the_hook() -> None:
    sys.path.insert(0, str(HOOK.parent))
    import guard_paths

    settings = json.loads((PROJECT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    matchers = [
        entry["matcher"]
        for entry in settings["hooks"]["PreToolUse"]
        if any("guard_paths" in hook["command"] for hook in entry["hooks"])
    ]
    routed = {tool for matcher in matchers for tool in matcher.split("|")}
    guarded = guard_paths.FILE_WRITE_TOOLS | guard_paths.FILE_READ_TOOLS | guard_paths.SHELL_TOOLS
    assert guarded <= routed


def test_multiline_script_writing_into_ideaverse_is_denied(guard: Guard) -> None:
    script = (
        "uv run python - <<'EOF'\n"
        "from pathlib import Path\n"
        f"vault = Path(r'{guard.ideaverse}')\n"
        "(vault / 'CORE' / 'x.md').write_text('x')\n"
        "EOF"
    )
    assert guard("Bash", {"command": script}) == "deny"
    one_liner = f"python -c \"p = Path(r'{guard.ideaverse}'); (p / 'a.md').write_text('x')\""
    assert guard("Bash", {"command": one_liner}) == "deny"


def test_only_commit_messages_are_stripped(guard: Guard) -> None:
    script = (
        "git status && uv run python - <<'EOF'\n"
        "import os\n"
        "os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings.prod'\n"
        "EOF"
    )
    assert guard("Bash", {"command": script}) == "deny"


def test_indirect_force_push_is_denied(guard: Guard) -> None:
    assert guard("Bash", {"command": 'bash -c "git push -f origin main"'}) == "deny"


def test_search_roots_that_contain_real_data_ask(guard: Guard) -> None:
    assert guard("Grep", {"pattern": "x", "path": str(guard.local)}) == "ask"
    assert guard("Glob", {"pattern": "PersonalVault/**", "path": str(guard.local)}) == "ask"
    assert guard("Glob", {"pattern": "**/*.py", "path": str(PROJECT)}) is None


def test_waitress_version_checks_are_allowed(guard: Guard) -> None:
    assert guard("Bash", {"command": "uv tree --package waitress"}) is None


def test_invalid_payload_fails_closed(guard: Guard) -> None:
    assert guard("Bash", "{not json") == "ask"


# --- Codex (AGENTS.md; .codex/config.toml) and MCP tools --------------------------


def patch(*headers: str) -> dict[str, str]:
    """A Codex `apply_patch` input: the patch text, one header per file."""
    body = "\n".join(f"{header}\n+x" for header in headers)
    return {"command": f"*** Begin Patch\n{body}\n*** End Patch"}


def test_codex_patches_into_protected_dirs_are_denied(guard: Guard) -> None:
    for header in ("*** Add File: {}", "*** Update File: {}", "*** Delete File: {}"):
        target = header.format(guard.ideaverse / "CORE" / "a.md")
        assert guard("apply_patch", patch(target), codex=True) == "deny"
    moved = patch("*** Update File: backend/x.py", f"*** Move to: {guard.data / 'x.py'}")
    assert guard("apply_patch", moved, codex=True) == "deny"
    secrets = patch(f"*** Add File: {PROJECT / '.env'}")
    assert guard("apply_patch", secrets, codex=True) == "deny"


def test_codex_patches_to_project_files_are_allowed(guard: Guard) -> None:
    edit = patch("*** Update File: backend/apps/sync/models.py", "*** Add File: docs/x.md")
    assert guard("apply_patch", edit, codex=True) is None


def test_codex_relative_patch_paths_follow_the_session_folder(guard: Guard) -> None:
    edit = patch("*** Add File: CORE/a.md")
    assert guard("apply_patch", edit, codex=True, cwd=guard.ideaverse) == "deny"


def test_codex_gets_deny_where_claude_would_be_asked(guard: Guard) -> None:
    """Codex hooks cannot ask; anything that needs the owner is refused with the reason."""
    read_real = {"command": f"cat {bash_style(guard.data / 'vault.sqlite3')}"}
    assert guard("Bash", read_real) == "ask"
    assert guard("Bash", read_real, codex=True) == "deny"
    harness = patch(f"*** Update File: {HOOK}")
    assert guard("apply_patch", harness, codex=True) == "deny"


def test_codex_shell_rules_match_claude(guard: Guard) -> None:
    assert guard("Bash", {"command": "git push --force origin main"}, codex=True) == "deny"
    assert guard("Bash", {"command": "uv run pytest backend"}, codex=True) is None


def test_codex_invalid_payload_fails_closed(guard: Guard) -> None:
    assert guard("Bash", "{not json", codex=True) == "deny"


def test_mcp_file_tools_are_guarded_by_their_path_arguments(guard: Guard) -> None:
    """Serena and other MCP servers read and write files outside the built-in tools."""
    write = {"relative_path": str(guard.ideaverse / "a.md"), "body": "x"}
    assert guard("mcp__serena__create_text_file", write) == "deny"
    assert guard("mcp__serena__replace_symbol_body", write) == "deny"
    read = {"relative_path": str(guard.data / "notes.txt")}
    assert guard("mcp__serena__read_file", read) == "ask"
    assert guard("mcp__serena__read_file", read, codex=True) == "deny"
    assert guard("mcp__serena__find_symbol", {"relative_path": "backend/apps"}) is None


def test_mcp_code_arguments_are_checked_like_shell_text(guard: Guard) -> None:
    """Serena 2.x has one tool, a Python REPL with shell, file and edit facades."""
    tool = "mcp__serena__serena_repl"
    write = f"s.fs.create_text_file(r'{guard.ideaverse / 'a.md'}', 'x')"
    assert guard(tool, {"session": "1", "code": write}) == "deny"
    shell = "s.shell.execute_shell_command('uv run python backend/manage.py shell "
    shell += "--settings=config.settings.prod')"
    assert guard(tool, {"session": "1", "code": shell}) == "deny"
    read = f"s.fs.read_file(r'{guard.data / 'notes.txt'}')"
    assert guard(tool, {"session": "1", "code": read}) == "ask"
    assert guard(tool, {"session": "1", "code": read}, codex=True) == "deny"
    lookup = "s.lsp.find_symbol('backup_now')"
    assert guard(tool, {"session": "1", "code": lookup}) is None


def test_codex_may_commit_but_never_push(guard: Guard) -> None:
    """Owner rule (2026-12-08): Codex commits, only Claude pushes after its review."""
    for command in ("git push", "git push origin main", "cd backend && git push -q"):
        assert guard("Bash", {"command": command}, codex=True) == "deny"
        assert guard("Bash", {"command": command}) is None
    commit = 'git commit -m "fix(sync): no push here"'
    assert guard("Bash", {"command": commit}, codex=True) is None
    assert guard("Bash", {"command": "git log --oneline -3"}, codex=True) is None
