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
        elif isinstance(node, ast.ImportFrom) and node.level > 1:
            # `from ..other import x` leaves the app; cross-app imports must be absolute.
            violations.append("." * node.level + (node.module or ""))
            continue
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
            if node.module == "apps" or node.module.count(".") == 1:
                # `from apps import vault` / `from apps.x import services`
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


HTTP_LAYER_FILES = {"api.py", "schemas.py"}
# Direct ORM access that would bypass the privacy filter in selectors.
ORM_BYPASS_ATTRS = {"objects", "_default_manager", "_base_manager", "raw", "cursor"}


# Shortcuts that query a model directly (`get_object_or_404(Model, ...)`).
ORM_SHORTCUTS = {"get_object_or_404", "get_list_or_404"}
# Raw database handles; flagged only when imported, since `connection` is a common name.
DB_HANDLES = {"connection", "connections"}


def orm_bypasses(source: str) -> list[str]:
    """Return ORM accesses in HTTP-layer code that skip selectors."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in ORM_BYPASS_ATTRS:
            found.append(node.attr)
        elif isinstance(node, ast.Name) and node.id in ORM_SHORTCUTS:
            found.append(node.id)
        elif isinstance(node, ast.alias) and node.name in ORM_SHORTCUTS | DB_HANDLES:
            found.append(f"import {node.name}")
    return sorted(found)


def test_orm_bypass_checker_flags_direct_queries() -> None:
    source = (
        "from django.shortcuts import get_object_or_404\n"
        "Fiction.objects.get(pk=1)\n"
        "get_object_or_404(Fiction, pk=1)\n"
        "selectors.get_fiction(mode=m)\n"
        "from django.db import connection\n"
        "class AccountOut(Schema):\n    connection: str\n"
    )
    assert orm_bypasses(source) == [
        "get_object_or_404",
        "import connection",
        "import get_object_or_404",
        "objects",
    ]


def test_http_layer_reads_only_through_selectors() -> None:
    problems = [
        f"{path.relative_to(APPS_DIR).as_posix()}: .{attr}"
        for path in APPS_DIR.glob("*/*.py")
        if path.name in HTTP_LAYER_FILES
        for attr in orm_bypasses(path.read_text(encoding="utf-8"))
    ]
    config_api = APPS_DIR.parent / "config" / "api.py"
    problems += [f"config/api.py: .{a}" for a in orm_bypasses(config_api.read_text("utf-8"))]
    assert problems == []


def test_checker_flags_model_imports_and_allows_services() -> None:
    source = (
        "from apps.vault.models import Entry\n"
        "import apps.vault.api\n"
        "from apps.vault import selectors, models\n"
        "from apps.vault.services import create_entry\n"
        "from apps.users.models import User\n"
        "from apps import vault\n"
        "from ..vault import models\n"
        "from . import models\n"
    )
    assert foreign_import_violations(source, own_app="users") == [
        "apps.vault.models",
        "apps.vault.api",
        "apps.vault.models",
        "apps.vault",
        "..vault",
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
