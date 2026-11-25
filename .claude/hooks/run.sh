#!/usr/bin/env bash
# Run a hook script with Python 3.14 via uv or, if uv is not on PATH, with any `python`
# (3.12+; ruff keeps hook code compatible, see pyproject per-file-target-version).
# Usage: run.sh <hook-name>   e.g. run.sh guard_paths
set -u
# Windows consoles default to cp1252; Vietnamese text in PROGRESS.md needs UTF-8.
export PYTHONUTF8=1
hook="$1"
script="${CLAUDE_PROJECT_DIR:-.}/.claude/hooks/$hook.py"
if command -v uv >/dev/null 2>&1; then
  uv run --no-project --quiet --python 3.14 python "$script"
else
  python "$script"
fi
code=$?
# Fail closed: if the guard could not even start, ask instead of silently allowing.
if [ "$hook" = "guard_paths" ] && [ "$code" -ne 0 ] && [ "$code" -ne 2 ]; then
  printf '%s' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask","permissionDecisionReason":"guard_paths hook could not run; check it before allowing."}}'
  exit 0
fi
exit "$code"
