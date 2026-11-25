"""PreToolUse guard for CLAUDE.md hard rules 3, 5 and 6.

- Ideaverse vault and the real app data dir: never written by Claude.
- Real app data dir: reading it asks first (its contents would leave the machine).
- Running against real data (`config.settings.prod`, `start.cmd`, waitress): denied;
  that is the owner's job.
- `.env` files: never read or written (secrets).
- Force-push, history deletion, `reset --hard`: denied.
- Committed migrations, hook code, Claude settings, `.mcp.json`: ask first.

Permission rules in settings.json are not a real security layer for shell commands, so
this hook inspects paths and shell text. It fails closed: any internal error becomes
"ask". Shell matching is a best-effort net, not a sandbox.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parent
PROJECT_DIR = HOOK_DIR.parents[1]

FILE_WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
FILE_READ_TOOLS = {"Read", "Grep", "Glob"}
SHELL_TOOLS = {"Bash", "PowerShell"}

# A shell command that names Ideaverse is blocked only when it also looks like a write;
# reading Ideaverse is allowed.
WRITE_HINTS = re.compile(
    r"(?<![\w-])(rm|rmdir|mv|cp|tee|touch|mkdir|chmod|truncate|dd|ln|install|unzip|tar"
    r"|del|erase|rd|ri|sc|ni|mi|cpi|ac|clc|rni|move|copy|ren|xcopy|robocopy)\s"
    r"|sed\s+-i|>>?"
    r"|\b(set-content|add-content|out-file|remove-item|move-item|copy-item|new-item"
    r"|rename-item|clear-content)\b"
    r"|\b(open|write_text|write_bytes|unlink|rmtree|remove|rename|replace)\s*\("
    r"|\bgit\b.*\b(commit|push|reset|checkout|switch|add|rm|mv|clean|stash|restore"
    r"|apply|merge|rebase|pull|init|tag)\b",
    re.IGNORECASE,
)
# Redirections to the null device or between streams are not writes.
HARMLESS_REDIRECTS = re.compile(r"\d?>>?\s*(/dev/null|\$null|nul\b)|\d>&\d", re.IGNORECASE)
ENV_FILE = re.compile(r"(^|[\s/\\'\"=:(])\.env(\.(?!example\b)[\w-]+)?(?![\w.-])")
# Rewrites and deletions of shared history need the owner (hard rule 6).
HISTORY_REWRITE = re.compile(
    r"\bgit\b[^|;&]*\bpush\b[^|;&]*(\s--force\b|\s--force-with-lease\b|\s-[a-z]*[fd][a-z]*\b"
    r"|\s--delete\b|\s--mirror\b|\s\+\S)"
    r"|\bgit\b[^|;&]*\breset\b[^|;&]*\s--hard\b",
    re.IGNORECASE,
)
REAL_DATA_RUN = re.compile(r"config\.settings\.prod|start\.cmd|waitress-serve", re.IGNORECASE)
# Bare names catch relative and unusual spellings ("../Ideaverse"). `personalvault-dev`
# (the dev data dir) and the repo name `personal-vault` do not match.
BARE_IDEAVERSE = re.compile(r"ideaverse", re.IGNORECASE)
BARE_DATA_DIR = re.compile(r"personalvault(?![\w-])", re.IGNORECASE)
HARNESS_FILES = (".claude/hooks/", ".claude/settings.json", ".claude/settings.local.json")
HARNESS_EXACT = (".mcp.json",)

Decision = tuple[str, str] | None


def protected_dirs() -> tuple[str, str]:
    """Return (ideaverse, real data dir), resolved exactly as the app resolves them."""
    sys.path.insert(0, str(PROJECT_DIR / "backend"))
    from config import env  # stdlib-only module shared with the app

    return normalise(str(env.ideaverse_path())), normalise(str(env.prod_data_dir()))


def normalise(raw: str, base: Path = PROJECT_DIR) -> str:
    """Absolute, lower-case, forward slashes; Git Bash `/c/...` → `c:/...`; `..` resolved."""
    text = os.path.expanduser(os.path.expandvars(raw.strip().strip("'\"")))
    text = text.replace("\\", "/")
    match = re.match(r"^/([a-zA-Z])/(.*)$", text)
    if match:
        text = f"{match.group(1)}:/{match.group(2)}"
    full = os.path.normpath(os.path.join(str(base), text))
    return full.replace("\\", "/").lower().rstrip("/")


def is_under(path: str, directory: str) -> bool:
    return path == directory or path.startswith(directory + "/")


def _is_committed_migration(path: str) -> bool:
    parts = path.split("/")
    if "migrations" not in parts or not path.endswith(".py") or path.endswith("__init__.py"):
        return False
    result = subprocess.run(
        ["git", "ls-files", "--error-unmatch", path],
        cwd=PROJECT_DIR,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def check_file_write(raw_path: str) -> Decision:
    path = normalise(raw_path)
    ideaverse, data_dir = protected_dirs()
    if is_under(path, ideaverse):
        return "deny", "Writing to the Ideaverse vault is forbidden (CLAUDE.md hard rule 3)."
    if is_under(path, data_dir):
        return "deny", "Writing to the real app data dir is forbidden (CLAUDE.md hard rule 3)."
    if ENV_FILE.search("/" + path.rsplit("/", 1)[-1]):
        return "deny", "`.env` files hold secrets; the owner edits them (CLAUDE.md hard rule 5)."
    project = normalise(str(PROJECT_DIR))
    relative = path[len(project) + 1 :] if is_under(path, project) else ""
    if relative.startswith(HARNESS_FILES) or relative in HARNESS_EXACT:
        return "ask", "This changes Claude's own guard rails (hooks, settings or MCP servers)."
    if relative and _is_committed_migration(relative):
        return "ask", "This migration is already committed; editing it can break other machines."
    return None


def check_file_read(raw_path: str) -> Decision:
    path = normalise(raw_path)
    if ENV_FILE.search("/" + path.rsplit("/", 1)[-1]):
        return "deny", "`.env` files hold secrets and must not be read."
    _, data_dir = protected_dirs()
    if is_under(path, data_dir):
        return "ask", "This reads the owner's real data, which would leave the machine."
    return None


def _expand_shell_text(command: str) -> str:
    """Lower-case the command and expand the env-var and home spellings of paths."""
    home = str(Path.home())
    local = os.environ.get("LOCALAPPDATA") or str(Path(home) / "AppData" / "Local")
    text = command.replace("\\", "/").lower()
    for name, value in (("localappdata", local), ("userprofile", home), ("home", home)):
        value = value.replace("\\", "/").lower()
        for spelling in (f"%{name}%", f"$env:{name}", f"${{{name}}}", f"${name}"):
            text = text.replace(spelling, value)
    text = re.sub(
        r"(^|[\s'\"=(])~/", lambda m: m.group(1) + home.replace("\\", "/").lower() + "/", text
    )
    return re.sub(r"(^|[\s'\"=(])/([a-z])/", r"\1\2:/", text)


def _mentions(text: str, directory: str, bare: re.Pattern[str]) -> bool:
    exact = re.compile(re.escape(directory) + r"(?![\w.-])")
    return bool(exact.search(text) or bare.search(text))


def check_command(command: str) -> Decision:
    if ENV_FILE.search(command):
        return "deny", "Shell access to `.env` is forbidden; it holds secrets."
    if HISTORY_REWRITE.search(command):
        return "deny", "Force-push, remote deletion and `reset --hard` need the owner."
    if REAL_DATA_RUN.search(command):
        return "deny", "Running against the real data is the owner's job (scripts\\start.cmd)."
    text = _expand_shell_text(command)
    looks_like_write = bool(WRITE_HINTS.search(HARMLESS_REDIRECTS.sub(" ", command)))
    ideaverse, data_dir = protected_dirs()
    if _mentions(text, ideaverse, BARE_IDEAVERSE) and looks_like_write:
        return "deny", "This command seems to write to the Ideaverse vault, which is forbidden."
    if _mentions(text, data_dir, BARE_DATA_DIR):
        if looks_like_write:
            return "deny", "This command seems to write to the real app data dir."
        return "ask", "This command reads the owner's real data, which would leave the machine."
    return None


def decide(payload: dict[str, object]) -> Decision:
    tool = str(payload.get("tool_name", ""))
    raw_input = payload.get("tool_input")
    tool_input = raw_input if isinstance(raw_input, dict) else {}
    if tool in FILE_WRITE_TOOLS:
        raw = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        return check_file_write(str(raw)) if raw else None
    if tool in FILE_READ_TOOLS:
        raw = tool_input.get("file_path") or tool_input.get("path") or ""
        return check_file_read(str(raw)) if raw else None
    if tool in SHELL_TOOLS:
        return check_command(str(tool_input.get("command", "")))
    return None


def emit(verdict: str, reason: str) -> None:
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": verdict,
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(output))


def main() -> int:
    try:
        decision = decide(json.load(sys.stdin))
    except Exception as error:  # fail closed on anything unexpected
        decision = "ask", f"guard_paths hook failed ({type(error).__name__}: {error})."
    if decision:
        emit(*decision)
    return 0


if __name__ == "__main__":
    sys.exit(main())
