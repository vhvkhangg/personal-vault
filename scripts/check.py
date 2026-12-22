"""The single quality gate: `uv run python scripts/check.py`.

Runs format, lint, types, import contracts, migrations, Django checks, tests with
coverage and a dependency audit. Prints only failures plus one summary line, and exits
non-zero if any step fails.

    --fast         skip the canary scan, coverage and audit (quick loops only)
    --only NAME    run one step (names: see STEPS)
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = Path(sysconfig.get_path("scripts"))
PY = sys.executable
MANAGE = [PY, "backend/manage.py"]
TEST_SETTINGS = "--settings=config.settings.test"
LINT_TARGETS = ["backend", "scripts", ".claude/hooks"]
# Brief §13: branch coverage ≥ 90% for users, vault, sync and privacy code, ≥ 80% overall.
CORE_COVERAGE = (
    "*/apps/users/*,*/apps/vault/*,*/apps/sync/*,"
    "*/apps/*/selectors.py,*/apps/*/selectors/*,"
    "*/apps/assistant/retrieval.py,*/apps/assistant/lookups.py"
)
MAX_OUTPUT_LINES = 200
# pytest-xdist: one test process per CPU core. The canary scan is one test per probe, so
# it spreads over them; a single test file run by hand stays in one process.
PARALLEL = ["-n", "auto"]
# Advisories with no fixed release that this app cannot reach (owner, 2026-12-22). Remove an
# entry, and upgrade, as soon as a fixed version exists: `docs/tech-stack.md` says why each is here.
UNFIXED_ADVISORIES = ["CVE-2026-137940"]  # pillow 13.0.0, ImageMath: never used here


def tool(name: str) -> str:
    return str(SCRIPTS / name)


def audit_command() -> list[str]:
    # pip-audit checks the locked requirements (with hashes), not the venv, so it does
    # not need pip inside the uv environment.
    requirements = Path(tempfile.gettempdir()) / "pv-check-requirements.txt"
    subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--all-groups",
            "--no-emit-project",
            "--quiet",
            "--format",
            "requirements.txt",
            "-o",
            str(requirements),
        ],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return [
        tool("pip-audit"),
        "-r",
        str(requirements),
        "--require-hashes",
        "--disable-pip",
        "--progress-spinner",
        "off",
        *(f"--ignore-vuln={advisory}" for advisory in UNFIXED_ADVISORIES),
    ]


@dataclass(frozen=True)
class Step:
    name: str
    command: Callable[[bool], list[str]]  # receives `fast`
    in_fast: bool = True


STEPS = [
    Step("format", lambda _: [tool("ruff"), "format", "--check", "--quiet", *LINT_TARGETS]),
    Step("lint", lambda _: [tool("ruff"), "check", "--quiet", *LINT_TARGETS]),
    Step("types", lambda _: [tool("mypy"), *LINT_TARGETS]),
    Step("imports", lambda _: [tool("lint-imports"), "--no-cache"]),
    Step(
        "migrations", lambda _: [*MANAGE, "makemigrations", "--check", "--dry-run", TEST_SETTINGS]
    ),
    Step("django", lambda _: [*MANAGE, "check", "--fail-level", "WARNING", TEST_SETTINGS]),
    Step("messages", lambda _: [PY, "scripts/compile_messages.py", "--check"]),
    Step(
        "tests",
        lambda fast: (
            [tool("pytest"), *PARALLEL, "--ignore=backend/tests/canary/test_canary.py"]
            if fast
            else [tool("pytest"), *PARALLEL, "--cov", "--cov-report=", "--cov-fail-under=80"]
        ),
    ),
    Step(
        "coverage-core",
        lambda _: [tool("coverage"), "report", "--include", CORE_COVERAGE, "--fail-under=90"],
        in_fast=False,
    ),
    Step("audit", lambda _: audit_command(), in_fast=False),
]


def run(step: Step, *, fast: bool, env: dict[str, str]) -> tuple[bool, str]:
    try:
        command = step.command(fast)
        result = subprocess.run(
            command,
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except subprocess.CalledProcessError as error:
        return False, f"could not prepare: {error}\n{error.stderr or ''}"
    except OSError as error:
        return False, f"could not start: {error}"
    output = (result.stdout + result.stderr).strip()
    return result.returncode == 0, output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fast",
        action="store_true",
        help="skip the canary scan, coverage and audit (quick loops only)",
    )
    parser.add_argument("--only", choices=[s.name for s in STEPS])
    args = parser.parse_args()
    fast = args.fast and args.only != "coverage-core"

    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    env = {**os.environ, "PYTHONPATH": str(REPO / "backend"), "PYTHONUTF8": "1"}
    steps = [
        s
        for s in STEPS
        if (args.only == s.name)
        or (args.only == "coverage-core" and s.name == "tests")
        or (not args.only and (s.in_fast or not fast))
    ]

    failed: list[str] = []
    started = time.monotonic()
    for step in steps:
        ok, output = run(step, fast=fast, env=env)
        if not ok:
            failed.append(step.name)
            lines = output.splitlines()
            shown = "\n".join(lines[-MAX_OUTPUT_LINES:])
            print(f"\n✗ {step.name}\n{shown}")
    elapsed = time.monotonic() - started
    mode = " (fast: no canary scan, coverage or audit)" if fast else ""
    if failed:
        print(
            f"\ncheck{mode}: FAILED {', '.join(failed)} ({len(steps) - len(failed)}/"
            f"{len(steps)} passed, {elapsed:.0f}s)"
        )
        return 1
    print(f"check{mode}: all {len(steps)} steps passed ({elapsed:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
