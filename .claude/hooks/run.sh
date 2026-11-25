#!/usr/bin/env bash
# Run a hook script with the project's Python (via uv) or, if uv is not on PATH,
# with any `python` found. Hook scripts are stdlib-only and work on Python 3.10+.
# Usage: run.sh <hook-name>   e.g. run.sh guard_paths
set -u
# Windows consoles default to cp1252; Vietnamese text in PROGRESS.md needs UTF-8.
export PYTHONUTF8=1
script="${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/$1.py"
if command -v uv >/dev/null 2>&1; then
  exec uv run --no-project --quiet --python 3.14 python "$script"
fi
exec python "$script"
