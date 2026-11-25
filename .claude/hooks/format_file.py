"""PostToolUse: format a Python file with ruff right after Claude edits it.

Only formats; lint errors are reported by `/check`, not here, so half-finished edits
do not trigger noise. Silently does nothing until the project has a pyproject.toml.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    payload = json.load(sys.stdin)
    raw = (payload.get("tool_input") or {}).get("file_path") or ""
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or ".")
    path = Path(raw)
    if path.suffix not in {".py", ".pyi"} or not path.is_file():
        return 0
    if not (project_dir / "pyproject.toml").is_file():
        return 0
    result = subprocess.run(
        ["uv", "run", "--frozen", "--quiet", "ruff", "format", "--quiet", str(path)],
        cwd=project_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        # Exit 2 on PostToolUse shows stderr to Claude without undoing the edit.
        sys.stderr.write(f"ruff format failed for {path.name}:\n{result.stderr[-2000:]}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
