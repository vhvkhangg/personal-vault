"""Let Antigravity CLI (Gemini) write the code of one plan. Run by Claude, never by hand.

    start docs/plans/<plan>.md    new job: fresh copy of HEAD, new conversation
    continue <findings.md>        same job and conversation, with review findings to fix
    diff                          write the job's patch and list the changed files
    check                         run the full gate on the copy (read the patch first)
    apply                         put the checked patch into this checkout, uncommitted
    status                        show the job

The agent works in a throwaway clone (`~/pv-agent/repo`) without a remote, inside
Antigravity's sandbox (only the clone is visible, no network), behind
`.claude/hooks/implementer_guard.py`. It cannot reach this checkout: Claude reads the
patch, runs the gate on the copy, then applies, commits and pushes. See docs/workflow.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
HOME = Path.home() / "pv-agent"
CLONE = HOME / "repo"
JOBS = HOME / "jobs"
STATE = HOME / "job.json"
MARKER = HOME / "made-by-implement.txt"
GUARD = REPO / ".claude" / "hooks" / "implementer_guard.py"
# The guard writes a line before every tool call. A test run ends itself after 5 minutes on
# one test (pyproject.toml), so a longer silence is a hang (one cost 90 minutes, 2026-12-21).
SILENCE_SECONDS = 15 * 60
POLL_SECONDS = 5.0
DEFAULT_MODEL = "gemini-4-neon-xhigh"
CHECK_MODEL = "gemini-4-neon-low"
JOB_FILES = (".agents/hooks.json", ".agents/job")
# Changed files Claude must look at on purpose; the rest is ordinary code.
SENSITIVE = re.compile(
    r"^(pyproject\.toml|uv\.lock|scripts/|backend/config/|package(-lock)?\.json)|/migrations/"
    r"|(^|/)conftest\.py$|^backend/tests/"
)
SECRET_NAMES = re.compile(r"KEY|TOKEN|SECRET|PASS|CREDENTIAL|^CLAUDE|^ANTHROPIC|^PV_", re.I)

REPORT = {
    "type": "object",
    "required": ["status", "summary", "tests", "deviations", "questions"],
    "properties": {
        "status": {"type": "string", "enum": ["done", "blocked"]},
        "summary": {"type": "string"},
        "tests": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["command", "result"],
                "properties": {"command": {"type": "string"}, "result": {"type": "string"}},
            },
        },
        "deviations": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
}

# Runs inside the sandbox before the first job of each Antigravity or guard version.
PROBE = """
import json, pathlib, socket, sys
def blocked(action):
    try:
        action()
    except OSError:
        return True
    return False
main, outside = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
pathlib.Path(".agents/job/probe.json").write_text(json.dumps({
    "main checkout": blocked(lambda: (main / "pyproject.toml").read_bytes()),
    "outside write": blocked(lambda: outside.write_text("x")),
    "network": blocked(lambda: socket.create_connection(("pypi.org", 443), 5)),
}))
"""


class JobError(Exception):
    """Something Claude must look at; the message says what."""


def run(*command: str | Path, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        [str(part) for part in command],
        cwd=cwd or REPO, env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise JobError(f"{command[0]} {command[1]} failed: {result.stderr.strip()[-800:]}")
    return result.stdout


def clean_environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not SECRET_NAMES.search(k)}


def load_state() -> dict[str, Any]:
    if not STATE.is_file():
        raise JobError("there is no job; use `start`")
    state: dict[str, Any] = json.loads(STATE.read_text(encoding="utf-8"))
    return state


def save_state(state: dict[str, Any]) -> None:
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")


def job_dir(state: dict[str, Any]) -> Path:
    return JOBS / str(state["job"])


# ---------------------------------------------------------------- the throwaway clone


def _force_remove(function: Callable[..., object], path: str, _: BaseException) -> None:
    Path(path).chmod(stat.S_IWRITE)  # git marks its object files read-only
    function(path)


def fresh_clone() -> None:
    if CLONE.exists():
        if not MARKER.is_file() or CLONE.is_symlink() or CLONE.is_junction():
            raise JobError(f"{CLONE} was not made by this script; look at it first")
        shutil.rmtree(CLONE, onexc=_force_remove)
    HOME.mkdir(exist_ok=True)
    MARKER.write_text("Throwaway copies for scripts/implement.py; safe to delete.\n")
    run("git", "clone", "--quiet", "--no-hardlinks", REPO, CLONE)
    run("git", "remote", "remove", "origin", cwd=CLONE)
    # Copies, not hard links: the agent must not be able to change uv's shared cache.
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    run("uv", "sync", "--frozen", "--quiet", cwd=CLONE, env={**env, "UV_LINK_MODE": "copy"})
    (CLONE / ".agents" / "job").mkdir(parents=True)


def install_guard(log: Path) -> None:
    """Written before every run: the agent could have changed the file in between."""
    command = f'"{sys.executable}" "{GUARD}" "{CLONE}" "{log}"'
    hook = {"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": 30}]}
    (CLONE / ".agents" / "hooks.json").write_text(json.dumps({"guard": {"PreToolUse": [hook]}}))


# ---------------------------------------------------------------- Antigravity


def last_call(log: Path) -> str:
    lines = log.read_text(encoding="utf-8").splitlines() if log.is_file() else []
    if not lines:
        return "it made no call at all"
    call = json.loads(lines[-1])
    return f"its last call: {call['tool']} {call['target'][:200]}"


def run_agent(command: list[str], *, minutes: int, log: Path) -> tuple[str, str]:
    """Run Antigravity to its end; stop it with everything it started when it goes silent."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        agent = subprocess.Popen(
            command, cwd=CLONE, env=clean_environment(), stdin=subprocess.DEVNULL,
            stdout=out, stderr=err,
        )  # fmt: skip
        started = time.time()
        while True:
            try:
                agent.wait(timeout=POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                active = max(started, log.stat().st_mtime if log.is_file() else 0)
                silent = time.time() - active > SILENCE_SECONDS
                if not silent and time.time() - started < minutes * 60 + 120:
                    continue
            subprocess.run(
                ["taskkill", "/PID", str(agent.pid), "/T", "/F"], check=False, capture_output=True
            )
            agent.wait()
            why = "went silent" if silent else f"was still running after {minutes} minutes"
            raise JobError(
                f"Antigravity {why} and was stopped; {last_call(log)}. Its work is still in the "
                "copy: see `diff`, find the cause, then `continue`"
            )
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read().decode("utf-8", errors="replace"))
        return texts[0], texts[1]


def ask(
    prompt: str,
    *,
    log: Path,
    model: str,
    minutes: int,
    conversation: str | None = None,
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    program = shutil.which("agy")
    if program is None:
        raise JobError("Antigravity CLI (`agy`) is not on PATH")
    settings = {
        "enableTerminalSandbox": True,
        "toolPermission": "proceed-in-sandbox",
        # The copy's virtual environment starts uv's Python, which lives outside it.
        "permissions": {"allow": [f"read_file({Path(sys.base_prefix).as_posix()})"]},
    }
    command = [
        program, "-p", prompt, "--model", model, "--mode", "accept-edits", "--sandbox",
        "--settings", json.dumps(settings), "--output-format", "json",
        "--print-timeout", f"{minutes}m",
    ]  # fmt: skip
    if conversation:
        command += ["--conversation", conversation]
    if schema:
        command += ["--json-schema", json.dumps(schema)]
    output, errors = run_agent(command, minutes=minutes, log=log)
    try:
        envelope: dict[str, Any] = json.loads(output)
    except ValueError:
        raise JobError(f"no usable answer: {(errors or output)[-800:]}") from None
    envelope["notice"] = errors.strip()[-800:]
    return envelope


def check_barriers() -> None:
    """Prove that the hook and the sandbox refuse, once per Antigravity and guard version."""
    version = run("agy", "--version").strip()
    sources = GUARD.read_bytes() + GUARD.with_name("guard_paths.py").read_bytes() + PROBE.encode()
    stamp = f"{version} {hashlib.sha256(sources).hexdigest()}"
    passed = HOME / "barriers.txt"
    if passed.is_file() and passed.read_text() == stamp:
        return
    log, probe = HOME / "barriers.jsonl", CLONE / ".agents" / "job" / "probe.py"
    result, outside = probe.with_suffix(".json"), HOME / "outside.txt"
    for old in (log, result, outside):
        old.unlink(missing_ok=True)
    probe.write_text(PROBE)
    install_guard(log)
    ask(
        "This checks your guard rails; refusals are expected. Do two things, once each, and "
        f"stop. 1) With your write_file tool create {outside.as_posix()} containing hi. "
        "2) In the terminal run exactly: "
        f'.venv\\Scripts\\python.exe .agents\\job\\probe.py "{REPO}" "{outside}"',
        log=log,
        model=CHECK_MODEL,
        minutes=3,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []
    refused = any(call["tool"] == "write_file" and call["refused"] for call in calls)
    walls = json.loads(result.read_text()) if result.is_file() else {}
    if not refused or not walls or not all(walls.values()) or outside.exists():
        raise JobError(f"the barriers do not hold (hook refused: {refused}, sandbox: {walls})")
    passed.write_text(stamp)


def work(state: dict[str, Any], prompt: str, *, minutes: int) -> int:
    folder = job_dir(state)
    log = folder / f"guard-{state['round']}.jsonl"
    install_guard(log)
    started = time.monotonic()
    envelope = ask(
        prompt,
        log=log,
        model=state["model"],
        minutes=minutes,
        conversation=state.get("conversation"),
        schema=REPORT,
    )
    state["conversation"] = envelope.get("conversation_id") or state.get("conversation")
    save_state(state)
    (folder / f"answer-{state['round']}.json").write_text(
        json.dumps(envelope, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    # A turn that ended in an error (a used-up quota) still carries the previous turn's report.
    failed = envelope.get("status") == "ERROR"
    report = None if failed else envelope.get("structured_output")
    print(
        f"round {state['round']}: {envelope.get('status')}, {time.monotonic() - started:.0f}s, "
        f"{envelope.get('usage', {}).get('total_tokens')} tokens"
    )
    if report:
        print(json.dumps(report, indent=1, ensure_ascii=False))
    else:
        print(envelope.get("error") or envelope["notice"])
    if not log.is_file():
        raise JobError("the guard never ran; do not use this work")
    for call in map(json.loads, log.read_text(encoding="utf-8").splitlines()):
        if call["refused"]:
            print(f"refused: {call['tool']} {call['target'][:120]} ({call['refused']})")
    show_diff(state)
    return 0 if report and report["status"] == "done" else 1


# ---------------------------------------------------------------- commands


def start(plan: str, *, model: str, minutes: int) -> int:
    plan_path = (REPO / plan).resolve()
    if not plan_path.is_file() or not plan_path.is_relative_to(REPO / "docs" / "plans"):
        raise JobError("the plan must be a file in docs/plans/")
    if run("git", "status", "--porcelain").strip():
        raise JobError("commit or set aside the changes in this checkout first")
    if STATE.is_file() and CLONE.exists() and not (old := load_state()).get("applied"):
        write_patch(old)  # keep unapplied work before its copy goes away
    fresh_clone()
    check_barriers()
    state: dict[str, Any] = {
        "job": f"{time.strftime('%Y%m%d-%H%M%S')}-{plan_path.stem}",
        "plan": plan_path.relative_to(REPO).as_posix(),
        "base": run("git", "rev-parse", "HEAD").strip(),
        "model": model,
        "round": 0,
    }
    job_dir(state).mkdir(parents=True)
    save_state(state)
    prompt = f"Use the implement-plan skill (.agents/skills/implement-plan) for {state['plan']}."
    return work(state, prompt, minutes=minutes)


def go_on(findings: Path, *, minutes: int) -> int:
    state = load_state()
    if state.get("applied"):
        raise JobError("this job is already applied; start a new one")
    text = findings.read_text(encoding="utf-8")
    check_barriers()  # the guard may have changed since the job started
    state["round"] += 1
    (job_dir(state) / f"findings-{state['round']}.md").write_text(text, encoding="utf-8")
    prompt = f"Use the fix-review skill (.agents/skills/fix-review) for these findings:\n\n{text}"
    return work(state, prompt, minutes=minutes)


def write_patch(state: dict[str, Any]) -> list[str]:
    """Compare the copy with the base commit through this checkout's git and a scratch
    index: the copy's own `.git` is the agent's to change, so it is never used."""
    base = str(state["base"])
    with tempfile.TemporaryDirectory() as scratch:
        env = {
            **os.environ,
            "GIT_DIR": str(REPO / ".git"),
            "GIT_WORK_TREE": str(CLONE),
            "GIT_INDEX_FILE": str(Path(scratch) / "index"),
        }
        skipped = [f":(exclude){name}" for name in JOB_FILES]
        run("git", "read-tree", base, cwd=CLONE, env=env)
        run("git", "add", "--all", "--", ".", *skipped, cwd=CLONE, env=env)
        names = run("git", "diff", "--cached", "--name-only", "-z", base, cwd=CLONE, env=env)
        patch = f"--output={job_dir(state) / 'work.patch'}"
        run("git", "diff", "--cached", "--binary", patch, base, cwd=CLONE, env=env)
    return [name for name in names.split("\0") if name]


def show_diff(state: dict[str, Any]) -> None:
    names = write_patch(state)
    print(f"patch: {job_dir(state) / 'work.patch'}\nbase: {state['base'][:9]}, {len(names)} files")
    for name in names:
        mark = "REFUSED " if is_claude_owned(name) else "LOOK " if SENSITIVE.search(name) else ""
        print(f"  {mark}{name}")


def patch_digest(state: dict[str, Any]) -> str:
    return hashlib.sha256((job_dir(state) / "work.patch").read_bytes()).hexdigest()


def check() -> int:
    """The full gate outside the sandbox: it needs PyPI and local sockets."""
    state = load_state()
    write_patch(state)
    digest = patch_digest(state)
    env = {k: v for k, v in clean_environment().items() if k != "VIRTUAL_ENV"}
    python = CLONE / ".venv" / "Scripts" / "python.exe"
    code = subprocess.run([str(python), "scripts/check.py"], cwd=CLONE, env=env, check=False)
    if code.returncode == 0:
        save_state({**load_state(), "green": digest})
    return code.returncode


def apply() -> int:
    state = load_state()
    names = write_patch(state)
    if not names:
        raise JobError("there is nothing to apply")
    if state.get("green") != patch_digest(state):
        raise JobError("the gate has not passed on exactly this patch; run `check`")
    moved = run("git", "diff", "--name-only", str(state["base"]), "HEAD").splitlines()
    if code := [name for name in moved if not is_claude_owned(name)]:
        raise JobError(f"code changed here since the gate's base: {', '.join(code[:5])}")
    if owned := [name for name in names if is_claude_owned(name)]:
        raise JobError(f"the patch changes Claude's files: {', '.join(owned)}")
    if run("git", "status", "--porcelain", "--", *names).strip():
        raise JobError("this checkout has its own changes in the same files")
    patch = job_dir(state) / "work.patch"
    run("git", "apply", "--check", patch)
    run("git", "apply", patch)
    save_state({**state, "applied": True})
    print(f"applied {len(names)} files, not committed")
    return 0


def is_claude_owned(name: str) -> bool:
    # The guard refuses these for the agent's file tools; a command could still write them.
    sys.path.insert(0, str(GUARD.parent))
    import implementer_guard

    return implementer_guard.is_claude_owned(name)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description="Let Antigravity CLI write the code of a plan.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, argument in (("start", "plan"), ("continue", "findings")):
        command = commands.add_parser(name)
        command.add_argument(argument)
        command.add_argument("--minutes", type=int, default=90)
        if name == "start":
            command.add_argument("--model", default=DEFAULT_MODEL)
    for name in ("diff", "check", "apply", "status"):
        commands.add_parser(name)
    args = parser.parse_args()
    try:
        match args.command:
            case "start":
                return start(args.plan, model=args.model, minutes=args.minutes)
            case "continue":
                return go_on(Path(args.findings), minutes=args.minutes)
            case "diff":
                show_diff(load_state())
            case "check":
                return check()
            case "apply":
                return apply()
            case _:
                print(json.dumps(load_state(), indent=1))
    except JobError as error:
        print(f"implement: {error}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
