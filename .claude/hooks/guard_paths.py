"""PreToolUse guard for AGENTS.md hard rules 3, 5 and 6.

- Ideaverse vault, the real app data dir and the real sync folder: never written by Claude.
- Real app data dir and sync folder: reading asks first (the contents would leave the
  machine).
- Running against real data (`config.settings.prod`, `start.cmd`, waitress): denied;
  that is the owner's job.
- `.env` files: never read or written (secrets).
- Force-push, history deletion, `reset --hard`: denied.
- Committed migrations, hook code, Claude settings, `.mcp.json`: ask first.

Permission rules in settings.json are not a real security layer for shell commands, so
this hook inspects paths and shell text. It fails closed: any internal error becomes
"ask". Shell matching is a best-effort net, not a sandbox.

The same hook guards Codex (`.codex/config.toml` runs it with `--codex`): its shell tool
is also called `Bash`, its file edits come as `apply_patch` text, and MCP tools (Serena)
are judged by their path arguments. Codex hooks cannot ask, so "ask" becomes "deny" with
the reason, and the owner decides.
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

# A shell segment that names a protected dir is blocked only when it also looks like a
# write; reading Ideaverse is allowed. Git is handled separately (see check_command).
WRITE_HINTS = re.compile(
    r"(?<![\w-])(rm|rmdir|mv|cp|tee|touch|mkdir|chmod|truncate|dd|ln|install|unzip|tar"
    r"|del|erase|rd|ri|sc|ni|mi|cpi|ac|clc|rni|move|copy|ren|xcopy|robocopy)\s"
    r"|sed\s+-i|>>?"
    r"|\b(set-content|add-content|out-file|remove-item|move-item|copy-item|new-item"
    r"|rename-item|clear-content)\b"
    r"|\b(open|write_text|write_bytes|unlink|rmtree|remove|rename|replace)\s*\("
    # Serena's REPL facades (`s.fs`, `s.edit`, `s.lsp`) that write files.
    r"|\b(create_text_file|replace_content|replace_in_files|replace_symbol_body"
    r"|insert_after_symbol|insert_before_symbol|rename_symbol|safe_delete_symbol)\s*\(",
    re.IGNORECASE,
)
GIT_WRITES = re.compile(
    r"\b(commit|push|reset|checkout|switch|add|rm|mv|clean|stash|restore|apply|merge"
    r"|rebase|pull|init|tag)\b",
    re.IGNORECASE,
)
# Redirections to the null device or between streams are not writes.
HARMLESS_REDIRECTS = re.compile(r"\d?>>?\s*(/dev/null|\$null|nul\b)|\d>&\d", re.IGNORECASE)
ENV_FILE = re.compile(r"(^|[\s/\\'\"=:(])\.env(\.(?!example\b)[\w-]+)?(?![\w.-])")
# Rewrites and deletions of shared history need the owner (hard rule 6).
HISTORY_REWRITE = re.compile(
    r"\bpush\b.*(\s--force\b|\s--force-with-lease\b|\s-[a-z]*[fd][a-z]*\b|\s--delete\b"
    r"|\s--mirror\b|\s--prune\b|\s\+\S|\s:\S)"
    r"|\breset\b.*\s--hard\b",
    re.IGNORECASE,
)
# Ways to start the app against the real data or restore over it (wsgi defaults to
# dev, but be safe).
REAL_DATA_RUN = re.compile(
    r"config\.settings\.prod|config\.wsgi|waitress-serve|waitress\s+import|waitress\.serve"
    r"|scripts[\\/]+(start|restore)\b",
    re.IGNORECASE,
)
# Commands that only read or print text: naming the prod settings there is harmless.
TEXT_ONLY_COMMANDS = {
    "cat", "type", "less", "more", "head", "tail", "grep", "rg", "findstr", "ls", "dir",
    "wc", "echo", "printf", "find", "get-content", "gc", "select-string", "sls",
    "get-childitem", "gci",
}  # fmt: skip
SEGMENT_SPLIT = re.compile(r"&&|\|\||[;|\n]")
ENV_ASSIGNMENT = re.compile(r"^(\w+=\S*\s+)+")
GIT_LOCATION = re.compile(r"\s(?:-C|--git-dir|--work-tree)(?:=|\s+)(\"[^\"]*\"|'[^']*'|\S+)")
# Commit messages only: anchored on `git ... commit` within one segment (no `;&|`).
GIT_QUOTED_MESSAGE = re.compile(
    r"((?<![\w./])git\s[^\n;&|]*?\bcommit\b[^\n;&|]*?\s(?:-m|--message)(?:=|\s+))"
    r"(\"(?:[^\"\\]|\\.)+\"|'[^']+')"  # non-empty, so the '' left behind never re-matches
)
GIT_MESSAGE = re.compile(r"(\s(?:-m|--message)(?:=|\s+))(\"(?:[^\"\\]|\\.)*\"|'[^']*'|\S+)")
# A heredoc fed to `git commit` (the message): keep the first line, drop the body.
GIT_HEREDOC = re.compile(
    r"((?<![\w./])git\s[^\n;&|]*?\bcommit\b[^\n;&|]*<<-?\s*['\"]?(\w+)['\"]?[^\n]*)"
    r"\n.*?\n\2[ \t]*(?=\n|$)",
    re.DOTALL,
)
# Relative spellings of the protected dirs that the exact-path check cannot see.
RELATIVE_IDEAVERSE = re.compile(r"(\.\./)+ideaverse(?![\w-])|downloads/ideaverse(?![\w-])")
RELATIVE_DATA_DIR = re.compile(r"appdata/local/personalvault(?![\w-])")
# The real sync passphrase lives in Windows Credential Manager under "PersonalVault"
# (prod settings); development uses "PersonalVault-dev". A command that names a key-store
# tool and the real entry would put the key to every real bundle into Claude's context.
KEY_STORE_TOOLS = re.compile(
    r"keyring|cmdkey|credread|get-storedcredential|credentialmanager|passwordvault",
    re.IGNORECASE,
)
REAL_KEY_ENTRY = re.compile(r"personalvault(?![\w-])", re.IGNORECASE)
# The same keys lie as text files in the real sync folder; before sync is turned on that
# folder is not known yet, so Google Drive's own folders count as real too.
KEY_FILE = re.compile(r"pv-chia", re.IGNORECASE)
GOOGLE_DRIVE = re.compile(r"/(my drive|drive của tôi)(?![\w-])", re.IGNORECASE)
KEY_FILE_REASON = "Reading a real sync key file is the owner's job."
HARNESS_FILES = (".claude/hooks/", ".claude/settings.json", ".claude/settings.local.json")
HARNESS_EXACT = (".mcp.json",)
# Codex `apply_patch`: one header per file the patch adds, changes, deletes or moves to.
PATCH_PATHS = re.compile(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)\s*$", re.M)
# An MCP tool whose name holds one of these verbs writes the paths it is given.
WRITE_VERBS = re.compile(r"create|write|replace|insert|delete|remove|rename|edit|move|patch")

Decision = tuple[str, str] | None


def protected_dirs() -> tuple[str, tuple[str, ...]]:
    """Return (ideaverse, real dirs), resolved exactly as the app resolves them. The real
    dirs are the real app data dir and, once the owner turns sync on, the real sync folder
    in Google Drive: both hold the owner's data."""
    sys.path.insert(0, str(PROJECT_DIR / "backend"))
    from config import env  # stdlib-only module shared with the app

    real = (env.prod_data_dir(), env.prod_sync_dir())
    return normalise(str(env.ideaverse_path())), tuple(
        normalise(str(d)) for d in real if d is not None
    )


def absolute(raw: str, base: Path = PROJECT_DIR) -> str:
    """Absolute path with forward slashes; Git Bash `/c/...` → `c:/...`; `..` resolved."""
    text = os.path.expanduser(os.path.expandvars(raw.strip().strip("'\"")))
    text = text.replace("\\", "/")
    match = re.match(r"^/([a-zA-Z])/(.*)$", text)
    if match:
        text = f"{match.group(1)}:/{match.group(2)}"
    full = os.path.normpath(os.path.join(str(base), text))
    return full.replace("\\", "/").rstrip("/")


def normalise(raw: str, base: Path = PROJECT_DIR) -> str:
    """Like `absolute`, lower-cased for comparisons (Windows paths ignore case)."""
    return absolute(raw, base).lower()


def is_under(path: str, directory: str) -> bool:
    return path == directory or path.startswith(directory + "/")


def is_under_any(path: str, directories: tuple[str, ...]) -> bool:
    return any(is_under(path, directory) for directory in directories)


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


def check_file_write(raw_path: str, base: Path = PROJECT_DIR) -> Decision:
    path = normalise(raw_path, base)
    ideaverse, real_dirs = protected_dirs()
    if is_under(path, ideaverse):
        return "deny", "Writing to the Ideaverse vault is forbidden (AGENTS.md hard rule 3)."
    if is_under_any(path, real_dirs):
        return "deny", "Writing to the real data or sync folder is forbidden (hard rule 3)."
    if ENV_FILE.search("/" + path.rsplit("/", 1)[-1]):
        return "deny", "`.env` files hold secrets; the owner edits them (AGENTS.md hard rule 5)."
    project = normalise(str(PROJECT_DIR))
    relative = path[len(project) + 1 :] if is_under(path, project) else ""
    if relative.startswith(HARNESS_FILES) or relative in HARNESS_EXACT:
        return "ask", "This changes Claude's own guard rails (hooks, settings or MCP servers)."
    # git pathspecs are case-sensitive, so ask git with the original spelling.
    original = absolute(raw_path, base)[len(project) + 1 :] if relative else ""
    if original and _is_committed_migration(original):
        return "ask", "This migration is already committed; editing it can break other machines."
    return None


def check_file_read(raw_path: str, base: Path = PROJECT_DIR) -> Decision:
    path = normalise(raw_path, base)
    if ENV_FILE.search("/" + path.rsplit("/", 1)[-1]):
        return "deny", "`.env` files hold secrets and must not be read."
    _, real_dirs = protected_dirs()
    in_real_place = is_under_any(path, real_dirs) or GOOGLE_DRIVE.search(path)
    if in_real_place and KEY_FILE.search(path.rsplit("/", 1)[-1]):
        return "deny", KEY_FILE_REASON
    if is_under_any(path, real_dirs):
        return "ask", "This reads the owner's real data, which would leave the machine."
    return None


def check_search(tool_input: dict[str, object], *, pattern_is_path: bool) -> Decision:
    """Grep/Glob: also ask when the search root *contains* the real data dir."""
    root = str(tool_input.get("path") or "")
    base = Path(absolute(root)) if root else PROJECT_DIR
    # Key files first: naming one is refused, while the folder itself only asks.
    for key in ("glob", "pattern") if pattern_is_path else ("glob",):
        value = tool_input.get(key)
        decision = check_file_read(absolute(str(value), base)) if value else None
        if decision and decision[0] == "deny":
            return decision
    if root:
        decision = check_file_read(root)
        if decision:
            return decision
        _, real_dirs = protected_dirs()
        if any(is_under(real, normalise(root)) for real in real_dirs):
            return "ask", "This search covers a folder that contains the owner's real data."
    for key in ("glob", "pattern") if pattern_is_path else ("glob",):
        value = tool_input.get(key)
        decision = check_file_read(absolute(str(value), base)) if value else None
        if decision:
            return decision
    return None


def _expand_shell_text(command: str) -> str:
    """Lower-case the command and expand the env-var and home spellings of paths."""
    home = str(Path.home())
    local = os.environ.get("LOCALAPPDATA") or str(Path(home) / "AppData" / "Local")
    # A Git Bash escaped space (`My\ Drive`) is a space, not a path separator.
    text = command.replace("\\ ", " ").replace("\\", "/").lower()
    for name, value in (("localappdata", local), ("userprofile", home), ("home", home)):
        value = value.replace("\\", "/").lower()
        for spelling in (f"%{name}%", f"$env:{name}", f"${{{name}}}", f"${name}"):
            text = text.replace(spelling, value)
    text = re.sub(
        r"(^|[\s'\"=(])~/", lambda m: m.group(1) + home.replace("\\", "/").lower() + "/", text
    )
    return re.sub(r"(^|[\s'\"=(])/([a-z])/", r"\1\2:/", text)


def _mentions_ideaverse(text: str, ideaverse: str) -> bool:
    exact = re.compile(re.escape(ideaverse) + r"(?![\w.-])")
    return bool(exact.search(text) or RELATIVE_IDEAVERSE.search(text))


def _mentions_real_dir(text: str, real_dirs: tuple[str, ...]) -> bool:
    exact = (re.compile(re.escape(real) + r"(?![\w.-])") for real in real_dirs)
    return any(e.search(text) for e in exact) or bool(RELATIVE_DATA_DIR.search(text))


def _first_word(segment: str) -> str:
    words = ENV_ASSIGNMENT.sub("", segment).split()
    if not words:
        return ""
    name = words[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe")


def check_git(segment: str, ideaverse: str, real_dirs: tuple[str, ...]) -> Decision:
    """Git writes only inside its own work tree, so only `-C`/`--git-dir` targets matter.

    Commit messages are ignored: they are text, and naturally name guarded topics.
    """
    text = GIT_MESSAGE.sub(r"\1''", segment)
    if ENV_FILE.search(text):
        return "deny", "Git access to `.env` is forbidden; it holds secrets."
    if HISTORY_REWRITE.search(text):
        return "deny", "Force-push, remote deletion and `reset --hard` need the owner."
    for target in GIT_LOCATION.findall(text):
        where = normalise(target)
        spelled = target.strip("'\"").replace("\\", "/").lower()
        in_ideaverse = is_under(where, ideaverse) or RELATIVE_IDEAVERSE.search(spelled)
        if in_ideaverse and GIT_WRITES.search(text):
            return "deny", "This git command writes to the Ideaverse vault, which is forbidden."
        if is_under_any(where, real_dirs):
            return "ask", "This git command touches the real data or sync folder."
    return None


def check_segment(segment: str, ideaverse: str, real_dirs: tuple[str, ...]) -> Decision:
    first = _first_word(segment)
    if first == "git":
        return check_git(segment, ideaverse, real_dirs)
    if re.search(r"(?<![\w./-])git\s", segment) and HISTORY_REWRITE.search(segment):
        # git started indirectly: `(git push -f)`, `bash -c "git push -f"`.
        return "deny", "Force-push, remote deletion and `reset --hard` need the owner."
    if ENV_FILE.search(segment):
        return "deny", "Shell access to `.env` is forbidden; it holds secrets."
    if first not in TEXT_ONLY_COMMANDS and REAL_DATA_RUN.search(segment):
        return "deny", "Running against the real data is the owner's job (scripts\\start.cmd)."
    text = _expand_shell_text(segment)
    looks_like_write = bool(WRITE_HINTS.search(HARMLESS_REDIRECTS.sub(" ", segment)))
    if looks_like_write and _mentions_ideaverse(text, ideaverse):
        return "deny", "This command seems to write to the Ideaverse vault, which is forbidden."
    if _mentions_real_dir(text, real_dirs):
        if looks_like_write:
            return "deny", "This command seems to write to the real data or sync folder."
        return "ask", "This command reads the owner's real data, which would leave the machine."
    return None


def _segments(command: str) -> list[str]:
    """Shell segments, with commit-message text dropped first, so `;` or `|` inside a
    message does not create fake segments."""
    text = GIT_HEREDOC.sub(r"\1", command)
    previous = None
    while previous != text:
        previous, text = text, GIT_QUOTED_MESSAGE.sub(r"\1''", text, count=1)
    return [segment.strip() for segment in SEGMENT_SPLIT.split(text)]


def check_codex_command(command: str) -> Decision:
    """Codex only (owner, 2026-12-08): it commits, and Claude pushes after its review."""
    for segment in _segments(command):
        if _first_word(segment) == "git" and re.search(r"\bpush\b", GIT_MESSAGE.sub("", segment)):
            return "deny", "Codex commits but never pushes; Claude pushes after its review."
    return None


def check_command(command: str) -> Decision:
    ideaverse, real_dirs = protected_dirs()
    segments = _segments(command)
    # Whole command: the folder and the file may be named in two steps (`cd …; cat …`).
    shell = _expand_shell_text("\n".join(s for s in segments if _first_word(s) != "git"))
    if KEY_FILE.search(shell) and (
        _mentions_real_dir(shell, real_dirs) or GOOGLE_DRIVE.search(shell)
    ):
        return "deny", KEY_FILE_REASON
    for segment in segments:
        decision = check_segment(segment, ideaverse, real_dirs)
        if decision:
            return decision
    # A multi-line script can name the vault on one line and write on another, so check
    # the non-git part as a whole too (a rare false deny is the safe side).
    rest = "\n".join(s for s in segments if _first_word(s) != "git")
    # Across lines too: a script may import the key store on one line and name the entry
    # on another. Commands that only print text are left out.
    runs = "\n".join(s for s in segments if _first_word(s) not in {"git", *TEXT_ONLY_COMMANDS})
    if KEY_STORE_TOOLS.search(runs) and REAL_KEY_ENTRY.search(runs):
        return "deny", "Reading the real sync passphrase is the owner's job (key store)."
    writes = WRITE_HINTS.search(HARMLESS_REDIRECTS.sub(" ", rest))
    if writes and _mentions_ideaverse(_expand_shell_text(rest), ideaverse):
        return "deny", "This command seems to write to the Ideaverse vault, which is forbidden."
    return None


def check_patch(patch: str, base: Path) -> Decision:
    """Codex `apply_patch`: every file the patch touches is a write."""
    for raw in PATCH_PATHS.findall(patch):
        decision = check_file_write(raw, base)
        if decision:
            return decision
    return None


def check_other_tool(tool: str, tool_input: dict[str, object], base: Path) -> Decision:
    """MCP tools (Serena and others): a `command` or `code` argument is checked like shell
    text (Serena 2.x is one Python REPL tool that runs shell commands and edits files);
    every argument whose name holds "path" is a read, or a write when the tool's name
    says it writes."""
    for key in ("command", "code"):
        if isinstance(tool_input.get(key), str):
            decision = check_command(str(tool_input[key]))
            if decision:
                return decision
    writes = WRITE_VERBS.search(tool.rsplit("__", 1)[-1].lower())
    check = check_file_write if writes else check_file_read
    for key, value in tool_input.items():
        if "path" in key.lower() and isinstance(value, str) and value:
            decision = check(value, base)
            if decision:
                return decision
    return None


def decide(payload: dict[str, object]) -> Decision:
    tool = str(payload.get("tool_name", ""))
    raw_input = payload.get("tool_input")
    tool_input = raw_input if isinstance(raw_input, dict) else {}
    cwd = payload.get("cwd")
    base = Path(cwd) if isinstance(cwd, str) and cwd else PROJECT_DIR
    if tool in FILE_WRITE_TOOLS:
        raw = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        return check_file_write(str(raw)) if raw else None
    if tool == "Read":
        raw = tool_input.get("file_path") or ""
        return check_file_read(str(raw)) if raw else None
    if tool in FILE_READ_TOOLS:
        # Glob's `pattern` is a path pattern; Grep's `pattern` is a regex, not a path.
        return check_search(tool_input, pattern_is_path=tool == "Glob")
    if tool in SHELL_TOOLS:
        return check_command(str(tool_input.get("command", "")))
    if tool == "apply_patch":
        return check_patch(str(tool_input.get("command", "")), base)
    return check_other_tool(tool, tool_input, base)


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
    codex = "--codex" in sys.argv[1:]
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        decision = decide(payload)
        tool_input = payload.get("tool_input")
        if codex and not decision and payload.get("tool_name") in SHELL_TOOLS:
            command = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
            decision = check_codex_command(str(command))
    except Exception as error:  # fail closed on anything unexpected
        decision = "ask", f"guard_paths hook failed ({type(error).__name__}: {error})."
    if decision and codex and decision[0] == "ask":
        decision = "deny", f"{decision[1]} Codex cannot ask: stop and tell the owner."
    if decision:
        emit(*decision)
    return 0


if __name__ == "__main__":
    sys.exit(main())
