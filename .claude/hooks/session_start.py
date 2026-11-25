"""SessionStart: give Claude the current state so work resumes without rereading docs.

Prints the "Now" section of docs/PROGRESS.md, `git status --short` and the last commits.
Stdout of a SessionStart hook becomes context for Claude.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

MAX_STATUS_LINES = 30


def progress_now(progress: Path) -> str:
    if not progress.is_file():
        return "(docs/PROGRESS.md not found)"
    lines = progress.read_text(encoding="utf-8").splitlines()
    section: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("## "):
            if inside:
                break
            inside = line.strip() == "## Now"
            continue
        if inside:
            section.append(line)
    return "\n".join(section).strip() or "(no '## Now' section)"


def git(project_dir: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=project_dir, capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else "(not a git repository)"


def main() -> int:
    payload = json.load(sys.stdin)
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or ".")
    status_lines = git(project_dir, "status", "--short").splitlines()
    status = "\n".join(status_lines[:MAX_STATUS_LINES]) or "(clean)"
    if len(status_lines) > MAX_STATUS_LINES:
        status += f"\n… {len(status_lines) - MAX_STATUS_LINES} more"
    parts = [
        "## PROGRESS — Now",
        progress_now(project_dir / "docs" / "PROGRESS.md"),
        "## git status --short",
        status,
        "## git log --oneline -5",
        git(project_dir, "log", "--oneline", "-5"),
    ]
    if payload.get("source") == "compact":
        parts.append(
            "Context was just compacted. Check docs/PROGRESS.md matches the real state "
            "before continuing."
        )
    sys.stdout.write("\n".join(parts) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
