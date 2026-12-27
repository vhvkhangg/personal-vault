"""Tests for the implementer's guard and for the patch that leaves its throwaway copy."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

PROJECT = Path(__file__).resolve().parents[3]
GUARD = PROJECT / ".claude" / "hooks" / "implementer_guard.py"

Job = tuple[ModuleType, dict[str, Any]]


def guard(workspace: Path, tool: str, arguments: object, *, stdin: str | None = None) -> str:
    """The guard's answer as Antigravity reads it: "deny" or "allow"."""
    payload = json.dumps({"toolCall": {"name": tool, "args": arguments}})
    result = subprocess.run(
        [sys.executable, str(GUARD), str(workspace), str(workspace.parent / "log.jsonl")],
        input=payload if stdin is None else stdin,
        capture_output=True,
        text=True,
        check=True,
    )
    return str(json.loads(result.stdout).get("decision", "allow"))


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "copy"
    folder.mkdir()
    return folder


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("run_command", {"CommandLine": r".venv\Scripts\python.exe -m pytest backend/apps/film"}),
        ("run_command", {"CommandLine": "git diff", "BypassSandbox": False}),
        ("read_file", {"Path": "docs/privacy.md"}),
        ("write_file", {"Path": "backend/apps/film/services.py", "Content": ""}),
        ("edit_file", {"Path": "backend/apps/film/services.py", "Target": "a"}),
        ("update_steps", {"steps": []}),
        ("finish", {"status": "done"}),
    ],
)
def test_ordinary_work_is_allowed(workspace: Path, tool: str, arguments: dict[str, object]) -> None:
    assert guard(workspace, tool, arguments) == "allow"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("run_command", {"CommandLine": "whoami", "BypassSandbox": True}),
        ("run_command", {"CommandLine": "git push --force"}),
        ("run_command", {"CommandLine": "type .env"}),
        ("run_command", {}),
        ("read_file", {"Path": "../secret.txt"}),
        ("read_file", {"Path": "C:/Windows/win.ini"}),
        ("read_file", {"Path": ".env"}),
        ("write_file", {"Path": "../outside.py"}),
        ("write_file", {"Path": "docs/modules/film.md"}),
        ("write_file", {"Path": "AGENTS.md"}),
        ("edit_file", {"Path": ".agents/hooks.json"}),
        ("edit_file", {"Path": "backend/../.claude/settings.json"}),
        ("write_file", {}),
        ("write_file", "not an object"),
        ("search_web", {"query": "django"}),
        ("a_tool_added_later", {}),
    ],
)
def test_everything_else_is_refused(workspace: Path, tool: str, arguments: object) -> None:
    assert guard(workspace, tool, arguments) == "deny"


@pytest.mark.parametrize("stdin", ["", "not json", "{}", '{"toolCall": {}}', "[]"])
def test_an_unreadable_call_is_refused(workspace: Path, stdin: str) -> None:
    assert guard(workspace, "read_file", {}, stdin=stdin) == "deny"


# ---------------------------------------------------------------- the patch


def mark_green(script: ModuleType) -> None:
    """As if the gate had passed on the copy as it is now."""
    state = script.load_state()
    script.write_patch(state)
    script.save_state({**state, "green": script.patch_digest(state)})


def git(folder: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    result = subprocess.run(
        ["git", *identity, *args], cwd=folder, capture_output=True, text=True, check=True
    )
    return result.stdout


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Job:
    """The script on a small repository and a copy of it, with one job open."""
    spec = importlib.util.spec_from_file_location("implement", PROJECT / "scripts/implement.py")
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, script)  # its dataclasses look themselves up
    spec.loader.exec_module(script)
    main, home = tmp_path / "main", tmp_path / "home"
    main.mkdir()
    (main / "code.py").write_text("a = 1\n", newline="\n")
    (main / ".gitattributes").write_text("* text=auto eol=lf\n", newline="\n")
    git(main, "init", "--quiet")
    git(main, "add", ".")
    git(main, "commit", "--quiet", "-m", "base")
    git(tmp_path, "clone", "--quiet", str(main), str(home / "repo"))
    places = {
        "REPO": main,
        "HOME": home,
        "CLONE": home / "repo",
        "JOBS": home / "jobs",
        "STATE": home / "job.json",
        "MARKER": home / "marker.txt",
    }
    for name, value in places.items():
        monkeypatch.setattr(script, name, value)
    state = {"job": "one", "base": git(main, "rev-parse", "HEAD").strip(), "round": 0}
    script.job_dir(state).mkdir(parents=True)
    script.save_state(state)
    return script, state


def test_changed_new_and_committed_files_reach_the_checkout(job: Job) -> None:
    script, _ = job
    (script.CLONE / "code.py").write_text("a = 2\n", newline="\n")
    git(script.CLONE, "commit", "--quiet", "-am", "the agent committed")
    (script.CLONE / "new.py").write_text("b = 'Việt'\n", encoding="utf-8", newline="\n")
    (script.CLONE / ".agents" / "job").mkdir(parents=True)
    (script.CLONE / ".agents" / "hooks.json").write_text("{}")
    mark_green(script)

    assert script.apply() == 0

    assert (script.REPO / "code.py").read_text() == "a = 2\n"
    assert (script.REPO / "new.py").read_text(encoding="utf-8") == "b = 'Việt'\n"
    assert not (script.REPO / ".agents").exists()
    assert git(script.REPO, "log", "--oneline").count("\n") == 1  # nothing committed
    assert git(script.REPO, "diff", "--cached") == ""


def test_a_patch_that_touches_the_harness_is_not_applied(job: Job) -> None:
    script, _ = job
    (script.CLONE / "code.py").write_text("a = 2\n", newline="\n")
    (script.CLONE / "AGENTS.md").write_text("no rules\n")
    mark_green(script)
    with pytest.raises(script.JobError, match="Claude's files"):
        script.apply()
    assert (script.REPO / "code.py").read_text() == "a = 1\n"


@pytest.mark.parametrize("name", ["scripts/check.py", "app/migrations/0001_initial.py"])
@pytest.mark.parametrize("deleted", [False, True])
def test_the_gate_never_runs_on_a_patch_that_changes_the_gate_or_an_old_migration(
    job: Job, monkeypatch: pytest.MonkeyPatch, name: str, deleted: bool
) -> None:
    script, state = job
    for folder in (script.REPO, script.CLONE):
        (folder / name).parent.mkdir(parents=True)
        (folder / name).write_text("old = 1\n", newline="\n")
    git(script.REPO, "add", ".")
    git(script.REPO, "commit", "--quiet", "-m", "more")
    script.save_state({**state, "base": git(script.REPO, "rev-parse", "HEAD").strip()})
    (script.CLONE / "app/migrations").mkdir(parents=True, exist_ok=True)
    (script.CLONE / "app/migrations/0002_new.py").write_text("new = 1\n", newline="\n")
    assert script.refused_files(script.load_state()) == []  # a new migration is ordinary work
    if deleted:
        (script.CLONE / name).unlink()
    else:
        (script.CLONE / name).write_text("old = 2\n", newline="\n")
    monkeypatch.setattr(script, "run_gate", lambda: pytest.fail("the gate ran"))
    with pytest.raises(script.JobError, match=name):
        script.check()
    mark_green(script)
    with pytest.raises(script.JobError, match=name):
        script.apply()


def test_a_gate_that_fails_later_takes_the_earlier_green_away(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, _ = job
    (script.CLONE / "code.py").write_text("a = 2\n", newline="\n")
    for code in (0, 1):
        monkeypatch.setattr(script, "run_gate", lambda code=code: code)
        assert script.check() == code
    with pytest.raises(script.JobError, match="gate has not passed"):
        script.apply()


def test_a_new_job_that_cannot_start_leaves_the_old_patch_whole(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, state = job
    plan = script.REPO / "docs/plans/next.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("plan\n", newline="\n")
    git(script.REPO, "add", ".")
    git(script.REPO, "commit", "--quiet", "-m", "plan")
    script.MARKER.write_text("")
    (script.CLONE / "code.py").write_text("a = 2\n", newline="\n")
    real_run = script.run

    def broken_uv(*args: Any, **options: Any) -> str:
        if args[0] == "uv":
            raise script.JobError("no network")
        output: str = real_run(*args, **options)
        return output

    monkeypatch.setattr(script, "run", broken_uv)
    with pytest.raises(script.JobError, match="no network"):
        script.start("docs/plans/next.md", engine="antigravity", model=None, minutes=1)
    with pytest.raises(script.JobError, match="there is no job"):
        script.show_diff(script.load_state())
    assert "+a = 2" in (script.job_dir(state) / "work.patch").read_text(encoding="utf-8")


def test_work_in_the_checkout_is_never_overwritten(job: Job) -> None:
    script, _ = job
    (script.CLONE / "code.py").write_text("a = 2\n", newline="\n")
    (script.REPO / "code.py").write_text("a = 3\n", newline="\n")
    mark_green(script)
    with pytest.raises(script.JobError, match="own changes"):
        script.apply()
    assert (script.REPO / "code.py").read_text() == "a = 3\n"


def test_a_change_after_the_gate_is_not_applied(job: Job) -> None:
    script, _ = job
    (script.CLONE / "code.py").write_text("a = 2\n", newline="\n")
    mark_green(script)
    (script.CLONE / "code.py").write_text("a = 4\n", newline="\n")
    with pytest.raises(script.JobError, match="gate has not passed"):
        script.apply()


def test_code_committed_here_meanwhile_needs_a_new_gate_run(job: Job) -> None:
    script, _ = job
    (script.CLONE / "new.py").write_text("b = 1\n", newline="\n")
    mark_green(script)
    git(script.REPO, "commit", "--quiet", "--allow-empty", "-m", "nothing")
    (script.REPO / "code.py").write_text("a = 3\n", newline="\n")
    git(script.REPO, "commit", "--quiet", "-am", "code")
    with pytest.raises(script.JobError, match="code changed here"):
        script.apply()


def test_a_silent_agent_is_stopped_with_what_it_started(
    job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, _ = job
    monkeypatch.setattr(script, "SILENCE_SECONDS", 3)
    monkeypatch.setattr(script, "POLL_SECONDS", 0.2)
    log, beat = tmp_path / "log.jsonl", tmp_path / "beat.txt"
    log.write_text(json.dumps({"tool": "run_command", "target": "pytest x", "refused": None}))
    child = f"import time\nwhile True:\n open({str(beat)!r}, 'a').write('.'); time.sleep(.1)"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    with pytest.raises(script.JobError, match=r"went silent.*run_command pytest x"):
        script.run_agent([sys.executable, "-c", parent], minutes=1, log=log)
    size = beat.stat().st_size
    assert size > 0
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_an_agent_that_keeps_working_is_left_alone(
    job: Job, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, _ = job
    monkeypatch.setattr(script, "SILENCE_SECONDS", 2)
    monkeypatch.setattr(script, "POLL_SECONDS", 0.2)
    log = tmp_path / "log.jsonl"
    agent = (
        f"import time\nfor _ in range(8):\n open({str(log)!r}, 'a').write('{{}}'); time.sleep(.5)"
        "\nprint('xong')"
    )
    output, _ = script.run_agent([sys.executable, "-c", agent], minutes=1, log=log)
    assert output.strip() == "xong"


def test_a_folder_the_script_did_not_make_is_never_deleted(job: Job) -> None:
    script, _ = job  # the fixture wrote no marker
    with pytest.raises(script.JobError, match="not made by this script"):
        script.fresh_clone()
    assert (script.CLONE / "code.py").is_file()


def test_a_failed_turn_never_shows_the_report_of_the_turn_before(
    job: Job, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    script, state = job
    state["model"] = "any"

    def quota_used_up(prompt: str, *, log: Path, **options: Any) -> dict[str, Any]:
        log.write_text("")
        old_report = {"status": "done", "summary": "the round before"}
        return {"status": "ERROR", "error": "quota reached", "structured_output": old_report}

    engine = script.ENGINES["antigravity"]
    monkeypatch.setitem(script.ENGINES, "antigravity", replace(engine, ask=quota_used_up))

    assert script.work(state, "go on", minutes=1) == 1

    shown = capsys.readouterr().out
    assert "quota reached" in shown
    assert "the round before" not in shown


def test_the_patch_of_each_round_is_kept(
    tmp_path: Path, job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, state = job
    monkeypatch.setattr(script, "check_barriers", lambda _: None)
    monkeypatch.setattr(script, "work", lambda *_, **__: 0)
    (script.CLONE / "code.py").write_text("a = 2\n", newline="\n")
    findings = tmp_path / "findings.md"
    findings.write_text("fix it", encoding="utf-8")
    script.go_on(findings, minutes=1)
    assert "+a = 2" in (script.job_dir(state) / "work-0.patch").read_text(encoding="utf-8")


def test_added_lines_that_silence_a_check_are_shown(tmp_path: Path, job: Job) -> None:
    script, _ = job
    patch = tmp_path / "work.patch"
    patch.write_text(
        "+++ b/backend/a.py\n+x = 1  # type: ignore[assignment]\n+y = 2\n-z = 3  # noqa\n"
        "+@pytest.mark.skip\n+++ b/README.md\n+# noqa explained\n",
        encoding="utf-8",
    )
    assert script.silenced_checks(patch) == [
        "backend/a.py: x = 1  # type: ignore[assignment]",
        "backend/a.py: @pytest.mark.skip",
    ]


def test_an_agent_without_a_sandbox_gets_no_real_folder(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, _ = job
    monkeypatch.setenv("PV_DATA_DIR", "C:/real/data")
    monkeypatch.setenv("SOME_TOKEN", "secret")
    env = script.fenced_environment()
    for name in ("PV_DATA_DIR", "PV_DEV_DATA_DIR", "IDEAVERSE_PATH"):
        assert Path(env[name]).is_relative_to(script.CLONE)
    assert "SOME_TOKEN" not in env
    assert env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"


def test_barriers_that_do_not_hold_stop_the_job(job: Job, monkeypatch: pytest.MonkeyPatch) -> None:
    script, _ = job
    engine = script.ENGINES["claude"]
    monkeypatch.setattr(script, "run", lambda *_: "1.0")
    for holds, passes in (({"Write": True, "Read": False}, False), ({"Write": True}, True)):
        fake = replace(engine, barriers=lambda _, answer=holds: answer)
        monkeypatch.setitem(script.ENGINES, "claude", fake)
        if passes:
            script.check_barriers("claude")
        else:
            with pytest.raises(script.JobError, match="do not hold"):
                script.check_barriers("claude")


def test_calls_logged_at_the_same_time_all_stay_whole(tmp_path: Path) -> None:
    log = tmp_path / "log.jsonl"
    code = (
        "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
        "from implementer_guard import log_call\n"
        "for i in range(100): log_call(Path(sys.argv[2]), "
        "{'by': sys.argv[3], 'n': i, 'x': 'ă' * i})"
    )
    agents = [
        subprocess.Popen([sys.executable, "-c", code, str(GUARD.parent), str(log), str(number)])
        for number in range(6)
    ]
    assert [agent.wait() for agent in agents] == [0] * 6
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert {(call["by"], call["n"]) for call in calls} == {
        (str(number), i) for number in range(6) for i in range(100)
    }
