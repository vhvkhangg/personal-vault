"""PreToolUse guard: block writes to protected places (CLAUDE.md hard rules 3 and 5).

- Ideaverse vault and the app data dir: never written by Claude.
- `.env` files: never read or written (they hold secrets).
- Committed migrations: ask the owner before editing.

Permission rules in settings.json are not a real security layer for shell commands,
so this hook inspects file paths and shell command text. Stdlib only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}

# A shell command that names a protected dir is blocked only when it also looks like a
# write. Reading Ideaverse is allowed.
WRITE_HINTS = re.compile(
    r"(?<![\w-])(rm|rmdir|mv|cp|tee|touch|mkdir|chmod|truncate|dd|ln|install|unzip|tar)\s"
    r"|sed\s+-i|>>?"
    r"|\b(set-content|add-content|out-file|remove-item|move-item|copy-item|new-item"
    r"|rename-item|clear-content)\b"
    r"|\bgit\b.*\b(commit|push|reset|checkout|switch|add|rm|mv|clean|stash|restore"
    r"|apply|merge|rebase|pull|init|tag)\b",
    re.IGNORECASE,
)
# Redirections to the null device or between streams are not writes.
HARMLESS_REDIRECTS = re.compile(r"\d?>>?\s*(/dev/null|\$null|nul\b)|\d>&\d", re.IGNORECASE)
ENV_FILE = re.compile(r"(^|[\s/\\'\"=:(])\.env(\.(?!example\b)[\w-]+)?(?![\w.-])")
# History rewrites need the owner (CLAUDE.md hard rule 6); permission rules miss
# variants such as `git push origin main --force`.
HISTORY_REWRITE = re.compile(
    r"\bgit\b[^|;&]*\bpush\b[^|;&]*(\s--force\b|\s--force-with-lease\b|\s-f\b|\s\+\S)"
    r"|\bgit\b[^|;&]*\breset\b[^|;&]*\s--hard\b",
    re.IGNORECASE,
)


def _normalise(raw: str) -> str:
    """Lower-case, forward slashes, and Git Bash `/c/...` turned into `c:/...`."""
    text = raw.strip().strip("'\"").replace("\\", "/").lower()
    match = re.match(r"^/([a-z])/(.*)$", text)
    if match:
        text = f"{match.group(1)}:/{match.group(2)}"
    return text.rstrip("/")


def _env_value(project_dir: Path, key: str) -> str | None:
    # The hook may read .env (Claude may not); only IDEAVERSE_PATH is taken from it.
    env_file = project_dir / ".env"
    if not env_file.is_file():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            return os.path.expandvars(value.strip().strip("'\""))
    return None


def protected_dirs(project_dir: Path) -> dict[str, str]:
    home = os.environ.get("USERPROFILE", str(Path.home()))
    local = os.environ.get("LOCALAPPDATA", str(Path(home) / "AppData" / "Local"))
    ideaverse = os.environ.get("IDEAVERSE_PATH") or _env_value(project_dir, "IDEAVERSE_PATH")
    return {
        "the Ideaverse vault": _normalise(ideaverse or str(Path(home) / "Downloads" / "Ideaverse")),
        "the app data dir": _normalise(str(Path(local) / "PersonalVault")),
    }


def _shell_forms(path: str) -> list[str]:
    """`c:/x/y` → also match `/c/x/y` as typed in Git Bash."""
    forms = [path]
    if re.match(r"^[a-z]:/", path):
        forms.append(f"/{path[0]}/{path[3:]}")
    return forms


def _is_committed_migration(file_path: Path, project_dir: Path) -> bool:
    parts = [p.lower() for p in file_path.parts]
    if "migrations" not in parts or file_path.suffix != ".py" or file_path.name == "__init__.py":
        return False
    result = subprocess.run(
        ["git", "ls-files", "--error-unmatch", str(file_path)],
        cwd=project_dir,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def check_file(raw_path: str, project_dir: Path) -> tuple[str, str] | None:
    path = _normalise(raw_path)
    for label, protected in protected_dirs(project_dir).items():
        if path == protected or path.startswith(protected + "/"):
            return "deny", f"Writing to {label} is forbidden (CLAUDE.md hard rule 3)."
    if ENV_FILE.search("/" + path.rsplit("/", 1)[-1]):
        return "deny", "`.env` files hold secrets; edit them by hand (CLAUDE.md hard rule 5)."
    file_path = Path(raw_path)
    if not file_path.is_absolute():
        file_path = project_dir / file_path
    if _is_committed_migration(file_path, project_dir):
        return "ask", "This migration is already committed; editing it can break other machines."
    return None


def check_command(command: str, project_dir: Path) -> tuple[str, str] | None:
    if ENV_FILE.search(command):
        return "deny", "Shell access to `.env` is forbidden; it holds secrets."
    if HISTORY_REWRITE.search(command):
        return "deny", "Force-push and `reset --hard` need the owner; ask them to run it."
    text = _normalise(command)
    looks_like_write = WRITE_HINTS.search(HARMLESS_REDIRECTS.sub(" ", command))
    for label, protected in protected_dirs(project_dir).items():
        if looks_like_write and any(form in text for form in _shell_forms(protected)):
            return "deny", f"This command seems to write to {label}, which is forbidden."
    return None


def main() -> int:
    payload = json.load(sys.stdin)
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or ".")
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}

    decision: tuple[str, str] | None = None
    if tool in FILE_TOOLS:
        raw = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        decision = check_file(raw, project_dir) if raw else None
    elif tool in SHELL_TOOLS:
        decision = check_command(tool_input.get("command", ""), project_dir)

    if decision:
        verdict, reason = decision
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": verdict,
                "permissionDecisionReason": reason,
            }
        }
        sys.stdout.write(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
