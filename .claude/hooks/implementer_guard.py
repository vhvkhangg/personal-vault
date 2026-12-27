"""PreToolUse guard for the implementer when it is Antigravity CLI (`scripts/implement.py`);
`claude_implementer_guard.py` is the one for Claude Code.

Usage: implementer_guard.py <workspace> <log file>   (the tool call comes on stdin)

The boundary is Antigravity's own sandbox: a command sees only the throwaway copy and has
no network. This hook covers what the sandbox does not, the agent's own file tools and the
request to leave the sandbox, and answers with a reason so the agent can go on or report.

Antigravity lets a call through when a hook crashes, so everything unknown or unexpected
is a "deny" here, and `scripts/implement.py` proves the hook works before trusting it.
"""

from __future__ import annotations

import json
import msvcrt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard_paths

WRITE_TOOLS = {"write_file", "edit_file"}
# `finish` hands in the structured report (`--json-schema`).
HARMLESS_TOOLS = {"update_steps", "manage_task", "finish"}
# The implementer writes product code and tests; Claude keeps the guide and the harness.
CLAUDE_OWNED = (
    ".claude/", ".agents/", ".codex/", ".github/", ".git/", "docs/",
    ".mcp.json", ".gitignore", ".gitattributes", "agents.md", "claude.md",
    "scripts/check.py", "scripts/implement.py",
)  # fmt: skip
STOP = "Do not work around this; if the task needs it, stop and report it as blocked."


def is_claude_owned(relative: str) -> bool:
    return relative.lower().startswith(CLAUDE_OWNED)


def path_refusal(raw: str, workspace: Path, *, writes: bool) -> str | None:
    """Why this file may not be read (or written), or None."""
    # `resolve` follows links, so a link inside the copy cannot lead out of it.
    path = (workspace / raw).resolve()
    if not path.is_relative_to(workspace.resolve()):
        return "only files inside the workspace may be used"
    relative = path.relative_to(workspace.resolve()).as_posix()
    if guard_paths.ENV_FILE.search("/" + path.name.lower()):
        return "`.env` files hold secrets"
    if writes and is_claude_owned(relative + "/"):  # the slash: a folder itself counts too
        return "specs, docs and the harness are Claude's files"
    return None


def refusal(tool: str, arguments: dict[str, object], workspace: Path) -> str | None:
    """Why this call is refused, or None to allow it."""
    if tool == "run_command":
        if arguments.get("BypassSandbox"):
            return "commands run only inside the sandbox"
        decision = guard_paths.check_command(str(arguments["CommandLine"]))
        return decision[1] if decision else None
    if tool == "read_file" or tool in WRITE_TOOLS:
        return path_refusal(str(arguments["Path"]), workspace, writes=tool in WRITE_TOOLS)
    if tool in HARMLESS_TOOLS:
        return None
    return f"the tool {tool!r} is not available here"


def log_call(log: Path, entry: dict[str, object]) -> None:
    """Add one line. The agent makes calls at the same time, and on Windows two appends can
    write over each other, so writers take turns (the first byte of a lock file)."""
    with log.with_suffix(".lock").open("ab") as turn:
        turn.seek(0)
        msvcrt.locking(turn.fileno(), msvcrt.LK_LOCK, 1)  # waits up to 10 s, then fails closed
        try:
            with log.open("a", encoding="utf-8") as lines:
                lines.write(json.dumps(entry) + "\n")
        finally:
            turn.seek(0)
            msvcrt.locking(turn.fileno(), msvcrt.LK_UNLCK, 1)


def main() -> int:
    try:
        workspace, log = Path(sys.argv[1]), Path(sys.argv[2])
        call = json.loads(sys.stdin.buffer.read().decode("utf-8"))["toolCall"]
        tool, arguments = str(call["name"]), call.get("args") or {}
        reason = refusal(tool, arguments, workspace)
        target = str(arguments.get("CommandLine") or arguments.get("Path") or "")
        log_call(log, {"tool": tool, "target": target, "refused": reason})
    except Exception as error:  # fail closed: a crash would let the call through
        reason = f"the guard failed ({type(error).__name__})"
    answer = {"decision": "deny", "reason": f"{reason}. {STOP}"} if reason else {}
    sys.stdout.write(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
