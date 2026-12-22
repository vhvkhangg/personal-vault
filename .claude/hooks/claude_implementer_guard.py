"""PreToolUse guard for the implementer when it is Claude Code (`scripts/implement.py`).

Usage: claude_implementer_guard.py <workspace> <log file>   (the hook input comes on stdin)

Claude Code has no OS sandbox on native Windows, so this guard is the boundary: a short
list of commands, files inside the throwaway copy only, everything else refused. It stops
mistakes, not malice: tests run the code the agent wrote, with the owner's rights. That is
why the job's environment points every data folder into the copy (`implement.py`).

It also holds back a report that says "done" until the light checks pass and tests ran
after the last edit (adapted from Superpowers' verification-before-completion and ECC's
quality gate, both MIT): the agent gets the failures and goes on working.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard_paths
from implementer_guard import STOP, path_refusal

READ_TOOLS = {"Read", "Grep", "Glob"}
WRITE_TOOLS = {"Edit", "Write"}
REPORT_TOOL = "StructuredOutput"
LIGHT_CHECKS = ("lint", "types", "imports", "migrations", "django", "messages")
MAX_HELD_REPORTS = 3
CHECK_SECONDS = 480

SEPARATORS = {"&&", "||", ";", "|"}
# Harmless redirections, dropped before the command is split into words.
REDIRECTS = re.compile(r"(?<!\S)(2>&1|[12]?>\s?/dev/null)(?!\S)")
SUBSTITUTION = re.compile(r"`|\$|<\(|>\(")
PARENT = re.compile(r"(^|[/\\])\.\.([/\\]|$)")
ABSOLUTE = re.compile(r"^([A-Za-z]:|[/\\~])")
VENV = re.compile(r"^(\./)?\.venv/scripts/([\w-]+?)(\.exe)?$")
READERS = {
    "ls", "cat", "head", "tail", "wc", "sort", "uniq", "cut", "diff", "echo", "true",
    "grep", "rg", "sed", "find",
}  # fmt: skip
CHANGERS = {"rm", "mv", "mkdir", "cp"}
GIT_READS = {"status", "diff", "log", "show", "grep", "ls-files", "blame"}
VENV_TOOLS = {"pytest", "ruff", "mypy", "lint-imports"}
MANAGE_COMMANDS = {"makemigrations", "check", "sqlmigrate", "showmigrations"}
SCRIPTS = {"scripts/check.py", "scripts/compile_messages.py"}
# The first plain word of these is a pattern or a program text, not a path.
PATTERN_FIRST = {"grep", "rg", "sed"}
# Options that run a program or write a file from an otherwise reading command.
UNSAFE_OPTIONS = {
    "git": ("--output", "--ext-diff", "--textconv", "-O", "--open-files-in-pager"),
    "rg": ("--pre",),
    "sort": ("-o", "--output", "--compress-program"),
    "find": ("-exec", "-ok", "-delete", "-fprint", "-fls"),
}
SED_PRINT = re.compile(r"^[\d,$ ]+p$")


def _split(command: str) -> list[list[str]] | None:
    """The simple commands of a line, or None when it uses more shell than that."""
    lexer = shlex.shlex(REDIRECTS.sub(" ", command), posix=True, punctuation_chars=";&|<>()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    parts: list[list[str]] = [[]]
    for word in lexer:
        if word in SEPARATORS or set(word) == {"\n"}:
            parts.append([])
        elif word and set(word) <= set(";&|<>()\n"):
            return None
        else:
            parts[-1].append(word)
    return [part for part in parts if part]


def _path_words(program: str, words: list[str]) -> list[str]:
    """The arguments that may name a file; an option's value counts too (`--x=path`)."""
    if program == "git":
        words = words[1:]
    plain = [word for word in words if not word.startswith("-")]
    pattern_first = program in PATTERN_FIRST and "-e" not in words
    skipped = plain[:1] if pattern_first else []
    found = plain[len(skipped) :]
    found += [word.split("=", 1)[1] for word in words if word.startswith("-") and "=" in word]
    # A short option may have its value glued on (`-f../x`).
    found += [word[2:] for word in words if re.match(r"-\w.", word)]
    return found


def _program_refusal(program: str, words: list[str]) -> str | None:
    """Why this program with these arguments is not on the list, or None."""
    if any(word.startswith(UNSAFE_OPTIONS.get(program, ())) for word in words if program != "git"):
        return f"`{program}` may only read here"
    if program == "git":
        if not words or words[0] not in GIT_READS:
            return "git may only read here; Claude commits after the review"
        if any(word.startswith(UNSAFE_OPTIONS["git"]) for word in words[1:]):
            return "git may only read here"
        return None
    if program == "sed":
        options = [word for word in words if word.startswith("-")]
        script = next((word for word in words if not word.startswith("-")), "")
        if options != ["-n"] or not SED_PRINT.match(script):
            return "sed may only print lines (`sed -n 10,20p file`); change files with Edit"
    if program == "rm" and any(re.match(r"-\w*[rR]|--recursive", word) for word in words):
        return "delete single files, never whole folders"
    if program in READERS or program in CHANGERS:
        return None
    return f"the command `{program}` is not on the implementer's list"


def _python_refusal(words: list[str]) -> str | None:
    if words[:1] == ["-m"] and words[1:2] and words[1] in VENV_TOOLS:
        return None
    script = words[0].replace("\\", "/").removeprefix("./") if words else ""
    if script in SCRIPTS:
        full = script == "scripts/check.py" and "--only" not in words
        return "run single steps (`check.py --only types`), not the whole gate" if full else None
    if script == "backend/manage.py" and words[1:2] and words[1] in MANAGE_COMMANDS:
        return None
    return "python runs only pytest, ruff, mypy, check.py, compile_messages.py and manage.py here"


def command_refusal(command: str, workspace: Path, cwd: Path) -> str | None:
    """Why this shell command is refused, or None to allow it."""
    decision = guard_paths.check_command(command)
    if decision:
        return decision[1]
    # `$` ends many patterns and `sed -n '5,$p'`; only an unquoted or expanding one matters.
    if SUBSTITUTION.search(re.sub(r"'[^']*'", "''", command)):
        return "no variables or command substitution: write the value itself"
    try:
        parts = _split(command)
    except ValueError:
        return "the quotes of this command do not match"
    if not parts:
        return "only simple commands joined by `&&`, `||`, `;` or `|`, without files redirected"
    for words in parts:
        program, rest = words[0].replace("\\", "/"), words[1:]
        venv = VENV.match(program.lower())
        name = venv.group(2) if venv else program.removesuffix(".exe")
        if venv and name == "python":
            reason = _python_refusal(rest)
        elif venv and name in VENV_TOOLS:
            reason = None
        elif venv or name in {"python", "uv", *VENV_TOOLS}:
            reason = "use the copy's own programs: `.venv/Scripts/python.exe -m pytest …`"
        else:
            reason = _program_refusal(name, rest)
        if reason:
            return reason
        for word in _path_words(name, rest):
            changes = name in CHANGERS
            if changes or ABSOLUTE.match(word) or PARENT.search(word):
                reason = path_refusal(guard_paths.absolute(word, cwd), workspace, writes=changes)
                if reason:
                    return reason
    return None


def refusal(tool: str, arguments: dict[str, object], workspace: Path, cwd: Path) -> str | None:
    """Why this call is refused, or None to allow it."""
    if tool == "Bash":
        if arguments.get("run_in_background"):
            return "run commands in the foreground; nobody collects a background one"
        return command_refusal(str(arguments["command"]), workspace, cwd)
    if tool in READ_TOOLS or tool in WRITE_TOOLS:
        # Read, Edit and Write need a file; Grep and Glob search the copy by default.
        raw = arguments["file_path"] if "Grep" != tool != "Glob" else arguments.get("path") or "."
        writes = tool in WRITE_TOOLS
        reason = path_refusal(guard_paths.absolute(str(raw), cwd), workspace, writes=writes)
        if reason:
            return reason
        glob = str(arguments.get("pattern" if tool == "Glob" else "glob") or "")
        if ABSOLUTE.match(glob) or PARENT.search(glob):
            return "search inside the workspace only"
        return None
    if tool == REPORT_TOOL:
        return None
    return f"the tool {tool!r} is not available here"


# ---------------------------------------------------------------- the report


def _calls(log: Path) -> list[dict[str, object]]:
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def untested_edit(calls: list[dict[str, object]]) -> bool:
    """Whether Python code changed after the last test run (refused calls do not count)."""
    for call in reversed([call for call in calls if not call["refused"]]):
        if call["tool"] == "Bash" and "pytest" in str(call["target"]):
            return False
        if call["tool"] in WRITE_TOOLS and str(call["target"]).endswith(".py"):
            return True
    return False


def _light_check(workspace: Path, step: str) -> str:
    python = workspace / ".venv" / "Scripts" / "python.exe"
    result = subprocess.run(
        [str(python), "scripts/check.py", "--only", step],
        cwd=workspace, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=CHECK_SECONDS, check=False,
    )  # fmt: skip
    return "" if result.returncode == 0 else f"[{step}]\n{result.stdout[-3000:]}"


def failed_checks(workspace: Path) -> str:
    """Format the copy, then the output of every light step that fails ("" when none)."""
    ruff = workspace / ".venv" / "Scripts" / "ruff.exe"
    subprocess.run([str(ruff), "format", "--quiet", "backend"], cwd=workspace, check=False)
    with ThreadPoolExecutor(max_workers=3) as pool:
        outputs = pool.map(lambda step: _light_check(workspace, step), LIGHT_CHECKS)
        return "\n".join(output for output in outputs if output)


def report_refusal(report: dict[str, object], workspace: Path, log: Path) -> str | None:
    """Hold back "done" until tests ran on the last edit and the light checks pass. After
    MAX_HELD_REPORTS the report goes through: Claude's gate finds what is left."""
    if report.get("status") != "done":
        return None
    calls = _calls(log)
    if sum(1 for call in calls if call["tool"] == REPORT_TOOL) >= MAX_HELD_REPORTS:
        return None
    if untested_edit(calls):
        return "not done yet: code changed after the last test run. Run the focused tests again"
    failures = failed_checks(workspace)
    if failures:
        return f"not done yet: fix these, run the focused tests, report again.\n{failures}"
    return None


def main() -> int:
    # The hook is set to block when it fails (`onFailure`); exit 2 blocks as well.
    try:
        workspace, log = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
        call = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        tool, arguments = str(call["tool_name"]), call["tool_input"]
        reason = refusal(tool, arguments, workspace, Path(str(call.get("cwd") or workspace)))
        held = None
        if tool == REPORT_TOOL and reason is None:
            held = report_refusal(arguments, workspace, log)
        target = str(
            arguments.get("command") or arguments.get("file_path") or arguments.get("path") or ""
        )
        entry = {"tool": tool, "target": target, "refused": reason or held}
        with log.open("a", encoding="utf-8") as lines:
            lines.write(json.dumps(entry) + "\n")
        message = f"{reason}. {STOP}" if reason else held
    except Exception as error:  # fail closed
        message = f"the guard failed ({type(error).__name__}). {STOP}"
    # An explicit "allow": the agent runs in `dontAsk` mode, which refuses the rest.
    output = {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny" if message else "allow",
        "permissionDecisionReason": message or "on the implementer's list",
    }
    sys.stdout.write(json.dumps({"hookSpecificOutput": output}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
