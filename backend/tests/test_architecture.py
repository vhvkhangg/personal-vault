"""Cross-app import rule (ADR-0005), which import-linter layers cannot express:
an app may import another app's `services` and `selectors` only."""

from __future__ import annotations

import ast
from pathlib import Path

APPS_DIR = Path(__file__).resolve().parents[1] / "apps"
ALLOWED_FOREIGN = {"services", "selectors"}


def foreign_import_violations(source: str, *, own_app: str) -> list[str]:
    """Return `apps.<other>...` imports that reach past services/selectors."""
    violations: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
            if node.module.count(".") == 1:  # `from apps.x import services`
                names = [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in names:
            parts = name.split(".")
            if parts[0] != "apps" or len(parts) < 2 or parts[1] == own_app:
                continue
            if len(parts) < 3 or parts[2] not in ALLOWED_FOREIGN:
                violations.append(name)
    return violations


def test_checker_flags_model_imports_and_allows_services() -> None:
    source = (
        "from apps.vault.models import Entry\n"
        "import apps.vault.api\n"
        "from apps.vault import selectors, models\n"
        "from apps.vault.services import create_entry\n"
        "from apps.users.models import User\n"
    )
    assert foreign_import_violations(source, own_app="users") == [
        "apps.vault.models",
        "apps.vault.api",
        "apps.vault.models",
    ]


def test_apps_import_other_apps_only_through_services_and_selectors() -> None:
    problems: list[str] = []
    for path in APPS_DIR.glob("*/**/*.py"):
        rel = path.relative_to(APPS_DIR)
        if "migrations" in rel.parts:
            continue
        found = foreign_import_violations(path.read_text(encoding="utf-8"), own_app=rel.parts[0])
        problems += [f"{rel.as_posix()}: {name}" for name in found]
    assert problems == []
