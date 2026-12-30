"""Cross-app import rule (ADR-0005), which import-linter layers cannot express:
an app may import another app's `services` and `selectors` only.

Named exceptions (ADR-0004, ADR-0005): `ALLOWED_NAMES` below, e.g. subclassing
`apps.vault.models.Entry` / `Work` and registering kinds and search sources."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.conf import settings
from django.db.models import Model

from apps.vault.models import Entry

APPS_DIR = Path(__file__).resolve().parents[1] / "apps"
ALLOWED_FOREIGN = {"services", "selectors"}
# module → names that may be imported from it by other apps (ADR-0004, ADR-0005).
ALLOWED_NAMES = {
    "apps.vault.index_hooks": {"IndexedEntry", "register"},
    "apps.assistant.entry_sources": {"EntryText", "register"},
    # A module's main record inherits Entry and Work; names and statuses use vault's enums.
    "apps.vault.models": {
        "Entry",
        "EntryName",  # finance wallet detail includes these shared record types
        "EntryPiece",
        "Tag",
        "Currency",  # the reference row provides each currency's precision
        "Country",  # location's country selector types the rows of the reference list
        "Work",
        "WorkPart",
        "ReleaseStatus",
        "ProgressStatus",
        "NameLanguage",
        "NAME_MAX_LENGTH",
        "PART_TITLE_MAX_LENGTH",
        "PART_TITLE_MESSAGE",
        "RATING_MIN",
        "RATING_MAX",
        "RATING_MESSAGE",
        "WORK_FIELD_ORDER",
        "WORK_YEAR_MESSAGE",
    },
    # Its responses extend the shared entry shape and error body.
    "apps.vault.schemas": {
        "EntryOut",
        "EntryTagOut",
        "ErrorOut",
        "MAX_TAG_FILTER",
        "NameIn",
        "NameOut",
    },
    "apps.vault.kinds": {"register"},
    # A module's entry admin reuses the shared admin pieces (trash on delete, names).
    "apps.vault.admin_kit": {
        "DateBox",  # the one box for a date, with the calendar
        "EntryAdminMixin",
        "EntryChoiceField",
        "EntryKindChoiceField",
        "FormModeMixin",
        "NamedEntryForm",
        "NumberBox",  # the one box for a number, never `type="number"`
        "WholeNumberField",  # the one field for a whole number
        "number_formfield",  # the same field for a number a model form takes from its model
        "STALE_CHECK_FIELD",  # hidden stale-state field name on custom admin pages
        "StaleDeleteMixin",
        "StaleFormMixin",
        "TagFilter",
        "TaggedEntryForm",
        "TitledEntryForm",
        "TrashDeleteMixin",  # pictures go to the trash as entries do
        "api_address",  # pictures and exports: the normal path or the NSFW section
        "check_page_mode",  # a form of its own, outside admin's add and change forms
        "entry_tag_choices",
        "pin_page",  # where a page that needs the PIN leads without it
        "record_token",  # stale-state token for a custom admin page
    },
    "apps.vault.admin_parts": {
        "WorkFilter",
        "WorkPartAdminMixin",
        "WorkPartFormMixin",
        "marked_part_line",
        "part_changes_from_form",
    },
    "apps.vault.admin_arcs": {"ArcsAdminMixin"},
    "apps.vault.admin_filters": {
        "RecordTypeFilter"
    },  # outbox and conflicts share this display filter
    # Enforce cross-record sync rules, and a module's own on a version the owner mixed.
    "apps.vault.record_checks": {"Edit", "register", "register_delete", "register_edit"},
    "apps.vault.delete_guards": {
        "register",
        "register_restore",
    },  # a module guards its entries against deletion or restore
    "apps.vault.mark_hooks": {"register"},  # a module follows a change of the NSFW mark
    "apps.vault.entry_boxes": {"register"},  # a module adds a box to every entry's page
    "apps.vault.entry_statuses": {"register"},  # a module says which statuses its entries have
    "apps.vault.name_keepers": {"register"},  # a module keeps the old name of a renamed entry
    "apps.vault.received_records": {"register"},  # sync reports whether an id was ever received
    "apps.vault.search_sources": {"register"},  # a module adds its text to search
    "apps.vault.trash_kinds": {
        "DeleteTexts",
        "TrashKind",
        "TrashLine",
        "TrashSummary",
        "register",
    },  # a module adds its own trashed record kind to "Thùng rác"
    # A module acts around backup and sync, adds page lines, and says which fields hold money,
    # say something only together, have words of their own or name records.
    "apps.sync.hooks": {
        "register",
        "register_amounts",
        "register_named",
        "register_names",
        "register_together",
        "register_words",
    },
    "apps.reader.scan_hooks": {"ScannedText", "register"},  # assistant receives each scan
    "apps.reader.schemas": {"ErrorOut"},  # Reader and assistant return the same 404
    "apps.reader.sources": {"IDEAVERSE_KEY", "label_of", "location_of"},
    # The sync read scope (every row): import-linter lets only `sync.records` use it.
    "apps.vault.internal": {
        "ENTRY_ENTITY",
        "OutboxTombstone",
        "TOMBSTONE",
        "RecordShapes",
        "entry_link",
        "every_record",  # the child process that reads a backup gives all of them
        "outbox_history",
        "outbox_revs_of",
        "outbox_tombstones",
        "read_rows",
        "record_models",  # the same child tells which records were there before it migrates
        "record_of",
        "unsent_changes",
    },
    # The sync write side: import-linter limits it to the apply and resolve services.
    "apps.vault.replica": {
        "ENTRY_ENTITY",
        "Prepared",
        "RefusedRecord",
        "Shapes",
        "check_edited",  # a version mixed by the owner passes the module's own rules
        "current_shapes",
        "delete_received",
        "link_exists",
        "local_rev",
        "mark_nsfw",  # an NSFW mark does not wait for the owner's choice
        "outbox_ancestors",
        "prepare_received",
        "Link",
        "delete_not_sent",
        "dependents",
        "record_model",
        "restamp",
        "without_links",
        "write_chosen",
        "write_received",
    },
    # A module registers its markdown exporter (docs/modules/portability.md).
    "apps.portability.exporters": {"Exporter", "ExportRow", "register"},
    # A module registers its import strategy; shared columns and parsing are pure or
    # resolve through vault, and people supplies the work importers' credit strategy.
    "apps.portability.importers": {
        "CheckedRow",
        "Column",
        "ImportContext",
        "Importer",
        "RowError",
        "register",
    },
    "apps.portability.parse": {"Cell", "match_label", "split_credit", "split_several"},
    "apps.portability.entry_columns": {
        "FAVORITE_COLUMN",
        "NAME_COLUMNS",
        "TAG_COLUMN",
        "EntryValues",
        "cell_text",
        "check_entry_cells",
        "name_error",
        "read_int",
        "read_label",
        "read_reference",
        "valid_name",
        "write_entry_extras",
    },
    "apps.portability.markdown": {"after_text", "as_frontmatter"},
    "apps.portability.work_columns": {
        "WorkValues",
        "check_work_cells",
        "work_columns",
        "write_work_extras",
    },
    # A work module registers its AI summary strategy (docs/modules/work-parts.md).
    "apps.portability.summaries.works": {
        "InvalidPartRange",
        "MAX_PROMPT_PARTS",
        "ParsedPart",
        "PartLine",
        "PromptScope",
        "StoredPart",
        "StoredWork",
        "TooManyPromptParts",
        "WorkText",
        "WorkWords",
        "build_meta_line",
        "register",
    },
    "apps.people.imports": {"CreditValue", "check_credits", "write_credits"},
}


ADMIN_ONLY_MODULES = {"apps.vault.admin_kit"}


def _is_admin_or_form_path(path: Path) -> bool:
    return (
        any(part in ("admin", "templatetags") for part in path.parts)
        or path.stem == "forms"
        or path.stem.startswith("admin")
    )


def foreign_import_violations(source: str, *, own_app: str, path: Path | None = None) -> list[str]:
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
            allowed = ALLOWED_NAMES.get(node.module)
            admin_only_blocked = (
                node.module in ADMIN_ONLY_MODULES
                and path is not None
                and not _is_admin_or_form_path(path)
            )
            if (
                not admin_only_blocked
                and allowed is not None
                and {alias.name for alias in node.names} <= allowed
            ):
                continue
            names = [node.module]
            # A package's `_` names and its submodules are its own, even when the module
            # itself is allowed (`from apps.vault.selectors import tags`).
            names += [
                f"{node.module}.{alias.name}"
                for alias in node.names
                if alias.name.startswith("_") or _is_package_part(node.module, alias.name)
            ]
            if node.module == "apps" or node.module.count(".") == 1:
                # `from apps import vault` / `from apps.x import services`
                names = [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in names:
            parts = name.split(".")
            if parts[0] != "apps" or len(parts) < 2 or parts[1] == own_app:
                continue
            private = parts[-1].startswith("_")
            # Only `apps.<x>.services` / `.selectors` themselves: their submodules (the
            # package's inside) and `_` names stay private to the app.
            if len(parts) < 3 or parts[2] not in ALLOWED_FOREIGN or len(parts) > 3 or private:
                violations.append(name)
    return violations + _attribute_violations(source, own_app=own_app)


def _is_package_part(module: str, name: str) -> bool:
    """Is `module.name` a submodule of another app's `selectors`/`services` package?"""
    parts = module.split(".")
    if len(parts) != 3 or parts[0] != "apps" or parts[2] not in ALLOWED_FOREIGN:
        return False
    package = APPS_DIR / parts[1] / parts[2]
    return (package / f"{name}.py").exists() or (package / name).is_dir()


def _attribute_violations(source: str, *, own_app: str) -> list[str]:
    """`selectors.tags…`, `services._x…`: reaching into another app's package through an
    attribute of a module that was imported the allowed way."""
    tree = ast.parse(source)
    bound: dict[str, str] = {}  # local name -> "apps.<x>.selectors" / ".services"
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.count(".") == 1:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        owner = ast.unparse(node.value)
        module = bound.get(owner, owner)
        parts = module.split(".")
        if len(parts) != 3 or parts[0] != "apps" or parts[1] == own_app:
            continue
        if parts[2] in ALLOWED_FOREIGN and (
            node.attr.startswith("_") or _is_package_part(module, node.attr)
        ):
            found.append(f"{module}.{node.attr}")
    return found


HTTP_LAYER_NAMES = ("api", "schemas")
# Direct ORM access that would bypass the privacy filter in selectors.
ORM_BYPASS_ATTRS = {"objects", "_default_manager", "_base_manager", "raw", "cursor"}


def layer_files(name: str, *, root: Path = APPS_DIR) -> list[Path]:
    """Return `<app>/<name>.py` and `<app>/<name>/**/*.py` under `root`, outside `tests/`."""
    matches = [*root.glob(f"*/{name}.py"), *root.glob(f"*/{name}/**/*.py")]
    return sorted(
        path for path in matches if path.is_file() and "tests" not in path.relative_to(root).parts
    )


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
        for name in HTTP_LAYER_NAMES
        for path in layer_files(name)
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
        "from apps.vault.models import Entry\n"
        "from apps.vault.kinds import register\n"
        "from apps.vault.kinds import REGISTRY\n"
        "from apps.vault import kinds\n"
        "from apps.vault.models import Entry, RATING_MAX\n"
        "from apps.vault.models import Entry, ENTRY_ENTITY\n"
        "from apps.vault.selectors.visibility import entry_rows\n"
        "from apps.vault.selectors import _with_entry_fields, entry_rows\n"
        "import apps.vault.services.core\n"
    )
    assert foreign_import_violations(source, own_app="users") == [
        "apps.vault.api",
        "apps.vault.models",
        "apps.vault",
        "..vault",
        "apps.vault.kinds",
        "apps.vault.kinds",
        "apps.vault.models",
        "apps.vault.selectors.visibility",
        "apps.vault.selectors._with_entry_fields",
        "apps.vault.services.core",
    ]


def test_checker_flags_reaching_into_a_package() -> None:
    source = (
        "from apps.vault.selectors import tags, visible\n"
        "from apps.vault import selectors as vs\n"
        "from apps.vault import services\n"
        "vs.tags._having_tags(1)\n"
        "vs.visible(1)\n"
        "services._require_private(1)\n"
        "services.core.create_entry(1)\n"
        "services.create_entry(1)\n"
    )
    assert sorted(foreign_import_violations(source, own_app="fiction")) == [
        "apps.vault.selectors.tags",
        "apps.vault.selectors.tags",
        "apps.vault.services._require_private",
        "apps.vault.services.core",
    ]


def test_admin_kit_is_only_allowed_in_admin_forms_and_templatetags() -> None:
    source = "from apps.vault.admin_kit import record_token\n"
    assert foreign_import_violations(
        source, own_app="finance", path=Path("finance/recurring.py")
    ) == ["apps.vault.admin_kit"]
    assert (
        foreign_import_violations(source, own_app="finance", path=Path("finance/admin/review.py"))
        == []
    )
    assert foreign_import_violations(source, own_app="feed", path=Path("feed/forms.py")) == []
    assert (
        foreign_import_violations(
            source, own_app="portability", path=Path("portability/templatetags/portability.py")
        )
        == []
    )
    assert (
        foreign_import_violations(
            source, own_app="portability", path=Path("portability/summaries/admin_views.py")
        )
        == []
    )


def test_apps_import_other_apps_only_through_services_and_selectors() -> None:
    problems: list[str] = []
    for path in APPS_DIR.glob("*/**/*.py"):
        rel = path.relative_to(APPS_DIR)
        if "migrations" in rel.parts or "tests" in rel.parts:
            continue  # tests set up and inspect any app's rows; the rule guards app code
        found = foreign_import_violations(
            path.read_text(encoding="utf-8"), own_app=rel.parts[0], path=rel
        )
        problems += [f"{rel.as_posix()}: {name}" for name in found]
    assert problems == []


def test_only_vault_calls_create_entry() -> None:
    problems = []
    for path in APPS_DIR.glob("*/**/*.py"):
        rel = path.relative_to(APPS_DIR)
        if rel.parts[0] == "vault" or "tests" in rel.parts or "migrations" in rel.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and (
                (isinstance(node.func, ast.Name) and node.func.id == "create_entry")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "create_entry")
            ):
                problems.append(f"{rel.as_posix()}:{node.lineno}")
    assert problems == []


# --- privacy rules that code shape must follow (.claude/rules/privacy.md) ------------

# Modules whose selectors take no mode, with the reason.
SELECTOR_MODE_EXEMPT = {
    "users": "reads machine-local rows with no vault data (docs/modules/users.md)",
    "reader": "a Reader page is never NSFW, so both modes read the same (docs/privacy.md)",
    "assistant": "an NSFW entry is in no answer, with the PIN too (docs/privacy.md)",
}
# These helpers do not read any rows.
PURE_SELECTOR_HELPERS = {
    ("feed/selectors.py", "current_fetch_state"),
    ("fiction/selectors.py", "next_place"),
    ("finance/selectors.py", "wallet_sort_key"),
    ("people/selectors/people.py", "relationship_kinds"),
    ("people/selectors/people.py", "relationship_text"),
    ("vault/selectors/arcs.py", "arc_line"),
    ("vault/selectors/arcs.py", "arc_range_text"),
    ("vault/selectors/arcs.py", "arc_style_of"),
    ("vault/selectors/arcs.py", "work_model_of"),
    ("vault/selectors/arcs.py", "work_sections"),
    ("vault/selectors/entries.py", "entry_kinds"),
    ("vault/selectors/entries.py", "entry_status_choices"),
    ("vault/selectors/entries.py", "kind_label"),
    ("vault/selectors/outbox.py", "record_label"),
    ("vault/selectors/tokens.py", "record_token"),
    ("vault/selectors/tokens.py", "state_token"),
    ("vault/selectors/works.py", "work_lines"),
}
# These selectors read the shipped administrative catalogue, which has no owner data.
OFFICIAL_UNIT_SELECTORS = {
    ("location/selectors.py", name)
    for name in (
        "province_rows", "ward_rows", "province_choices", "ward_choices", "get_province",
        "get_ward", "list_provinces", "province_wards", "search_wards", "search_provinces",
        "find_wards", "find_province",
    )
}  # fmt: skip
# Finance has no hidden record (docs/privacy.md: only the NSFW mark hides, and a wallet
# cannot have it), and a category or a transaction is no entry: both modes read the same.
FINANCE_SELECTORS_OF_BOTH_MODES = {
    ("finance/selectors.py", name)
    for name in (
        "category_rows", "list_categories", "ordered_category_rows", "get_category",
        "stored_wallet", "wallet_has_entries", "wallet_has_repeats", "wallet_entry_dates",
        "categories_with_ledger_entries", "categories_with_recurring",
        # Returns transaction ids only across every recorded turn (including repeats whose wallet
        # is in the trash) so nothing about such a repeat shows and restoring never clashes.
        "taken_entry_ids",
        # Returns mail ids only across every transaction (including trashed wallets) and checks
        # whether a bank mail id/message_id is already stored here.
        "mail_ids_with_entries",
        "bank_mail_exists",
        "filter_ledger_wallet", "filter_ledger_currency",
        "filter_ledger_category", "filter_ledger_period", "filter_ledger_source",
        "ledger_sum",
        "ledger_category_options",
    )
}  # fmt: skip
# Conflict guards for record kinds that are never NSFW; return ids only for a yes-or-no check.
CONFLICT_GUARD_SELECTORS = {
    ("sync/selectors.py", "records_in_conflict"),
    ("sync/selectors.py", "incoming_conflict_links"),
}


def selector_functions_missing_mode(source: str) -> list[str]:
    """Public functions in a selectors module must take `mode` keyword-only, no default."""
    missing = []
    for node in ast.parse(source).body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name.startswith(
            "_"
        ):
            continue
        args = node.args
        kwonly = {
            arg.arg: default for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        }
        if "mode" not in kwonly or kwonly["mode"] is not None:
            missing.append(node.name)
    return missing


def test_mode_checker_flags_missing_or_defaulted_mode() -> None:
    source = (
        "def ok(qs, *, mode): ...\n"
        "def no_mode(qs): ...\n"
        "def positional(mode): ...\n"
        "def defaulted(*, mode=None): ...\n"
        "def _private_helper(x): ...\n"
        "async def ok_async(qs, *, mode): ...\n"
        "async def async_no_mode(qs): ...\n"
        "async def async_positional(mode): ...\n"
        "async def async_defaulted(*, mode=None): ...\n"
        "async def _private_async(x): ...\n"
    )
    assert selector_functions_missing_mode(source) == [
        "no_mode",
        "positional",
        "defaulted",
        "async_no_mode",
        "async_positional",
        "async_defaulted",
    ]


def test_layer_files_finds_module_and_package_spellings_outside_tests(tmp_path: Path) -> None:
    expected = [
        tmp_path / "alpha" / "api.py",
        tmp_path / "beta" / "api" / "__init__.py",
        tmp_path / "beta" / "api" / "nested" / "routes.py",
    ]
    ignored = [
        tmp_path / "alpha" / "other.py",
        tmp_path / "alpha" / "api_extra.py",
        tmp_path / "beta" / "api" / "tests" / "test_routes.py",
        tmp_path / "gamma" / "tests" / "api.py",
        tmp_path / "tests" / "api.py",
    ]
    for path in (*expected, *ignored):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    assert layer_files("api", root=tmp_path) == sorted(expected)


def test_selectors_take_the_privacy_mode() -> None:
    files = layer_files("selectors")
    assert any(path.parent.name == "selectors" for path in files), "the vault package is found"
    for extra in ("old_versions", "status_line"):  # reads of `sync` beside its selectors
        found = layer_files(extra)
        assert len(found) == 1
        files += found
    problems = [
        f"{path.relative_to(APPS_DIR).as_posix()}: {name}"
        for path in files
        if path.relative_to(APPS_DIR).parts[0] not in SELECTOR_MODE_EXEMPT
        for name in selector_functions_missing_mode(path.read_text(encoding="utf-8"))
        if (path.relative_to(APPS_DIR).as_posix(), name)
        not in PURE_SELECTOR_HELPERS
        | OFFICIAL_UNIT_SELECTORS
        | FINANCE_SELECTORS_OF_BOTH_MODES
        | CONFLICT_GUARD_SELECTORS
    ]
    assert problems == []


def test_reader_and_assistant_never_name_the_private_mode() -> None:
    """They are exempt above because they read as PUBLIC, with the PIN or without it."""
    naming = {
        path.relative_to(APPS_DIR).as_posix()
        for app in ("assistant", "reader")
        for path in (APPS_DIR / app).rglob("*.py")
        if {"tests", "migrations"}.isdisjoint(path.relative_to(APPS_DIR).parts)
        and "PrivacyMode.PRIVATE" in path.read_text(encoding="utf-8")
    }
    assert naming == set()


def test_finance_report_uses_mode_aware_selectors() -> None:
    for name, allowed in (
        ("reports.py", {"share_text"}),
        ("duplicates.py", {"find_duplicate_groups"}),
        ("checks.py", {"compare_wallet_checks"}),
        (
            "budgets.py",
            {
                "budget_record_id",
                "budget_rev",
                "editable_month_bounds",
                "is_editable_month",
                "parse_month_day",
                "parse_budget_month",
                "budget_for",
                "amount_for",
                "budget_state",
                "budget_status_text",
                "budget_notice_text",
                "passed_budgets_text",
            },
        ),
        (
            "recurring.py",
            {
                "turn_id",
                "turn_rev",
                "row_state",
                "split_row_state",
                "displaced_turn_ids",
                "is_turn_settled",
                "matches_look_alike",
            },
        ),
    ):
        source = (APPS_DIR / "finance" / name).read_text(encoding="utf-8")
        assert orm_bypasses(source) == []
        assert set(selector_functions_missing_mode(source)) <= allowed
    assert orm_bypasses((APPS_DIR / "finance" / "periods.py").read_text(encoding="utf-8")) == []
    assert orm_bypasses((APPS_DIR / "finance" / "schedule.py").read_text(encoding="utf-8")) == []


@pytest.mark.django_db
def test_record_type_formatter_never_queries_the_database(django_assert_num_queries: Any) -> None:
    from apps.vault.selectors import record_label

    with django_assert_num_queries(0):
        assert record_label("vault.entry") == "Bản ghi chính"
        assert record_label("vault.unlisted") == "Bản ghi khác"


def entry_models() -> list[type[Model]]:
    """Entry, its child types, and records that belong to an entry (foreign key)."""
    found = []
    for model in django_apps.get_models():
        owned = any(
            (field.many_to_one or field.one_to_one) and issubclass(field.related_model, Entry)
            for field in model._meta.concrete_fields
            if field.related_model is not None and isinstance(field.related_model, type)
        )
        if issubclass(model, Entry) or owned:
            found.append(model)
    return found


def test_entry_models_show_only_their_id() -> None:
    # Admin logs, messages and dropdowns use str(obj): titles must never get there.
    # Tags and groups too: their names can be private (docs/modules/vault.md → Slice 5).
    models = [*entry_models(), django_apps.get_model("vault", "Tag"),
              django_apps.get_model("vault", "TagGroup")]  # fmt: skip
    assert Entry in models
    for model in models:
        instance = model()
        # Unsaved child types have no pk yet (it is the parent link); their `id` is set.
        assert str(instance) == str(getattr(instance, "id", None)), model.__name__


def test_api_routes_are_never_hidden_from_the_schema() -> None:
    # The canary scan lists API operations from the OpenAPI schema; a hidden route
    # (include_in_schema=False) could share a path with a listed one and escape it.
    hidden = [
        path.relative_to(APPS_DIR).as_posix()
        for path in layer_files("api")
        if "include_in_schema" in path.read_text(encoding="utf-8")
    ]
    assert hidden == []


def _mode_strings() -> set[str]:
    from apps.users import selectors as user_selectors
    from shared import privacy

    keys = {
        user_selectors.UNLOCKED_AT_KEY,
        user_selectors.LAST_ACTION_KEY,
        user_selectors.PROCESS_KEY,
    }
    attributes = {
        privacy.REQUEST_MODE_ATTR,
        privacy.NSFW_ONLY_ATTR,
        privacy.STILL_PRIVATE_ATTR,
    }
    return {*keys, *attributes, "privacy_mode", "session"}


MODE_STRINGS = _mode_strings()  # `getattr(request, "session")` and the like


WAIT_SESSION_KEYS = {
    "apps/portability/admin_views.py": "portability_import",
    "apps/portability/summaries/admin_views.py": "portability_summaries",
}


def mode_deciders(source: str, *, wait_file_session: str | None = None) -> list[str]:
    """What in `source` could decide the privacy mode or the scope of the NSFW section: the
    session, the mode function, the session keys or the request attributes that carry them."""
    tree = ast.parse(source)
    allowed_sessions: set[ast.AST] = set()
    # The import and summary views store only their waiting upload/text in the session.
    # Limit each exception to exact get, pop and bracket accesses to its one key.
    key_definition = wait_file_session is not None and any(
        isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "SESSION_KEY" for target in node.targets
        )
        and isinstance(node.value, ast.Constant)
        and node.value.value == wait_file_session
        for node in tree.body
    )
    if key_definition:
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"get", "pop"}
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "SESSION_KEY"
            ):
                allowed_sessions.add(node.func.value)
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Name)
                and (node.slice.id == "SESSION_KEY")
            ):
                allowed_sessions.add(node.value)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in {
            "session",
            "privacy_mode",
            "privacy_nsfw_only",
            "privacy_still_private",
            "REQUEST_MODE_ATTR",
            "NSFW_ONLY_ATTR",
            "STILL_PRIVATE_ATTR",
        }:
            if node.attr != "session" or node not in allowed_sessions:
                found.append(node.attr)
        elif isinstance(node, ast.Name) and node.id in {
            "privacy_mode",
            "UNLOCKED_AT_KEY",
            "LAST_ACTION_KEY",
            "PROCESS_KEY",
            "REQUEST_MODE_ATTR",
            "NSFW_ONLY_ATTR",
            "STILL_PRIVATE_ATTR",
        }:
            found.append(node.id)
        elif isinstance(node, ast.alias) and node.name in {
            "privacy_mode",
            "REQUEST_MODE_ATTR",
            "NSFW_ONLY_ATTR",
            "STILL_PRIVATE_ATTR",
        }:
            found.append(node.name)
        elif isinstance(node, ast.Constant) and node.value in MODE_STRINGS:
            found.append(repr(node.value))
    return found


def test_checker_finds_mode_deciders() -> None:
    source = (
        "request.session.get(k)\n"
        "from apps.users.selectors import privacy_mode\n"
        "setattr(request, REQUEST_MODE_ATTR, m)\n"
        "x = LAST_ACTION_KEY\n"
        "setattr(request, privacy.NSFW_ONLY_ATTR, True)\n"
        "request.privacy_nsfw_only = True\n"
        "setattr(request, 'privacy_nsfw_only', True)\n"
        "setattr(request, privacy.STILL_PRIVATE_ATTR, check)\n"
        "request.privacy_still_private = check\n"
        "nsfw_only(request)\n"  # reading the scope decides nothing
        "still_private(request)\n"
    )
    assert set(mode_deciders(source)) == {
        "session",
        "privacy_mode",
        "REQUEST_MODE_ATTR",
        "LAST_ACTION_KEY",
        "NSFW_ONLY_ATTR",
        "privacy_nsfw_only",
        "'privacy_nsfw_only'",
        "STILL_PRIVATE_ATTR",
        "privacy_still_private",
    }


def test_checker_only_allows_the_import_file_session_key() -> None:
    for key in ("portability_import", "portability_summaries"):
        source = (
            f'SESSION_KEY = "{key}"\n'
            "request.session[SESSION_KEY] = {}\n"
            "request.session.pop(SESSION_KEY, None)\n"
            "request.session.get(SESSION_KEY)\n"
            "request.session.get(some_other_key)\n"
        )
        assert mode_deciders(source, wait_file_session=key) == ["session"]
        assert len(mode_deciders(source, wait_file_session="other_key")) == 4


def test_only_users_decides_the_privacy_mode() -> None:
    # The canary scan runs its full matrix in one session state and samples the others:
    # sound only while the mode is decided from the session in `users` alone, and handed
    # on only through `shared.privacy.request_mode`.
    backend = APPS_DIR.parent
    allowed = {"apps/users/", "shared/privacy.py"}
    files = [
        *APPS_DIR.glob("**/*.py"),
        *(backend / "config").glob("**/*.py"),
        *(backend / "shared").glob("**/*.py"),
    ]
    deciders = [
        f"{rel}: {', '.join(found)}"
        for path in files
        for rel in [path.relative_to(backend).as_posix()]
        if "tests" not in Path(rel).parts and not any(rel.startswith(a) for a in allowed)
        for found in [
            mode_deciders(
                path.read_text(encoding="utf-8"),
                wait_file_session=WAIT_SESSION_KEYS.get(rel),
            )
        ]
        if found
    ]
    assert deciders == []


def attribute_setters(source: str) -> list[str]:
    """`setattr` calls in `source` that set the mode or the scope of a request."""
    return [
        node.args[1].id
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "setattr"
        and isinstance(node.args[1], ast.Name)
        and node.args[1].id in {"REQUEST_MODE_ATTR", "NSFW_ONLY_ATTR", "STILL_PRIVATE_ATTR"}
    ]


def test_only_the_middleware_opens_the_nsfw_section() -> None:
    backend = APPS_DIR.parent
    setters = {
        path.relative_to(backend).as_posix(): found
        for path in [*(APPS_DIR / "users").glob("*.py"), backend / "shared" / "privacy.py"]
        if (found := set(attribute_setters(path.read_text(encoding="utf-8"))))
    }
    assert setters == {
        "apps/users/middleware.py": {"REQUEST_MODE_ATTR", "NSFW_ONLY_ATTR", "STILL_PRIVATE_ATTR"},
        "shared/privacy.py": {"REQUEST_MODE_ATTR"},  # `handle_as_public` only hides
    }


def test_the_pin_is_asked_about_after_the_messages_are_stored() -> None:
    """`PrivacyModeMiddleware` asks when the answer is ready. Messages kept in the session after
    that would have the old session saved again."""
    order = settings.MIDDLEWARE
    asks = order.index("apps.users.middleware.PrivacyModeMiddleware")
    assert asks < order.index("django.contrib.messages.middleware.MessageMiddleware")


SCOPE = "only_nsfw"


def functions_with_a_scope(source: str) -> set[str]:
    """Functions whose lists can be narrowed to the NSFW section."""
    return {
        node.name
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and SCOPE in {arg.arg for arg in node.args.kwonlyargs}
    }


def handlers_without_the_scope(
    source: str, *, scoped: set[str], markable: set[str]
) -> tuple[list[str], int]:
    """Handlers of an `api.py` that call a function of `scoped` without
    `only_nsfw=nsfw_only(request)`, or answer a page of `markable` models with no such call;
    and how many calls pass it."""
    problems, passed = [], 0
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef):
            continue
        calls = [
            {keyword.arg: ast.unparse(keyword.value) for keyword in call.keywords}
            for call in ast.walk(node)
            if isinstance(call, ast.Call) and ast.unparse(call.func).split(".")[-1] in scoped
        ]
        right = [call for call in calls if call.get(SCOPE) == "nsfw_only(request)"]
        passed += len(right)
        paged = any(ast.unparse(one).startswith("paginate(") for one in node.decorator_list)
        answers = ast.unparse(node.returns) if node.returns else ""
        lists_markable = paged and any(answers == f"QuerySet[{name}]" for name in markable)
        if len(right) < len(calls) or (lists_markable and not right):
            problems.append(node.name)
    return problems, passed


def test_scope_checker_finds_a_list_that_forgets_the_section() -> None:
    source = (
        "@router.get('')\n@paginate(P)\n"
        "def good(request) -> QuerySet[Fiction]:\n"
        "    return selectors.list_fiction(mode=m, only_nsfw=nsfw_only(request))\n"
        "@router.get('')\n@paginate(P)\n"
        "def forgets(request) -> QuerySet[Fiction]:\n"
        "    return selectors.list_fiction(mode=m)\n"
        "@router.get('')\n@paginate(P)\n"
        "def other_way(request) -> QuerySet[Fiction]:\n    return selectors.rows(mode=m)\n"
        "@router.get('')\ndef fixed(request) -> None:\n"
        "    selectors.list_fiction(mode=m, only_nsfw=True)\n"
        "@router.get('')\n@paginate(P)\n"
        "def places(request) -> QuerySet[Place]:\n    return selectors.list_places(mode=m)\n"
    )
    found = handlers_without_the_scope(source, scoped={"list_fiction"}, markable={"Fiction"})
    assert found == (["forgets", "other_way", "fixed"], 1)


def test_every_api_list_of_a_kind_that_can_be_nsfw_passes_the_scope() -> None:
    from apps.vault.kinds import can_be_nsfw

    markable = {"Entry"} | {
        model.__name__
        for model in django_apps.get_models()
        if issubclass(model, Entry) and model is not Entry and can_be_nsfw(model.entry_kind())
    }
    assert {"Fiction", "Film", "Person", "Account", "Collection"} <= markable
    scoped = {
        name
        for layer in ("selectors", "services")
        for path in layer_files(layer)
        for name in functions_with_a_scope(path.read_text(encoding="utf-8"))
    }
    problems, passed = [], 0
    for path in layer_files("api"):
        found, right = handlers_without_the_scope(
            path.read_text(encoding="utf-8"), scoped=scoped, markable=markable
        )
        problems += [f"{path.parent.name}: {name}" for name in found]
        passed += right
    assert problems == []
    # The five kinds, entries, tags, the trash (list, empty, pictures), two searches, two exports,
    # the check of the pictures (what it found, how it goes) and their repair.
    assert passed == 17


def creators_without_the_mark(source: str, *, creators: set[str]) -> tuple[list[str], set[str]]:
    """Handlers of an `api.py` that call a service of `creators` and give the mark of the path,
    `nsfw=nsfw_only(request)`, neither to it nor to `vault.check_nsfw`; and the services called."""
    problems, called = [], set()
    for node in ast.parse(source).body:
        if not isinstance(node, ast.FunctionDef):
            continue
        calls = [call for call in ast.walk(node) if isinstance(call, ast.Call)]
        names = {ast.unparse(call.func).split(".")[-1] for call in calls} & creators
        marked = any(
            ast.unparse(call.func).split(".")[-1] in {*creators, "check_nsfw"}
            and keyword.arg == "nsfw"
            and ast.unparse(keyword.value) == "nsfw_only(request)"
            for call in calls
            for keyword in call.keywords
        )
        called |= names
        if names and not marked:
            problems.append(node.name)
    return problems, called


def test_mark_checker_finds_a_create_that_forgets_the_section() -> None:
    source = (
        "def gives(request):\n    services.create_film(mode=m, nsfw=nsfw_only(request))\n"
        "def checks(request):\n    vault.check_nsfw(k, mode=m, nsfw=nsfw_only(request))\n"
        "    services.create_note(mode=m)\n"
        "def forgets(request):\n    services.create_note(mode=m)\n"
        "def fixed(request):\n    services.create_film(mode=m, nsfw=False)\n"
        "def elsewhere(request):\n    log(nsfw=nsfw_only(request))\n    save_items(ids, mode=m)\n"
        "def no_entry(request):\n    services.create_tag(mode=m)\n"
    )
    creators = {"create_film", "create_note", "save_items"}
    assert creators_without_the_mark(source, creators=creators) == (
        ["forgets", "fixed", "elsewhere"],
        creators,
    )


def test_every_api_create_of_an_entry_takes_the_mark_from_the_path() -> None:
    creators = {"save_items"} | {  # a saved feed item becomes an article
        f"create_{model._meta.model_name}"
        for model in django_apps.get_models()
        if issubclass(model, Entry) and model is not Entry and model.__module__.startswith("apps.")
    }
    problems, called = [], set()
    for path in layer_files("api"):
        found, names = creators_without_the_mark(
            path.read_text(encoding="utf-8"), creators=creators
        )
        problems += [f"{path.parent.name}: {name}" for name in found]
        called |= names
    assert problems == []
    assert called == creators  # a create under another name would escape the check above


# Cross-cutting apps sit beside the feature apps; feature apps register into them
# (docs/architecture.md → Dependencies between apps).
CROSS_CUTTING = {"assistant", "portability", "reader", "sync"}
CROSS_CUTTING_MAY_IMPORT = {
    "assistant": {"reader", "vault"},
    "portability": {"vault"},
    "sync": {"vault"},
}


def imported_apps(source: str) -> set[str]:
    """The `apps.<x>` labels that `source` imports."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
            if node.module == "apps":
                modules = [f"apps.{alias.name}" for alias in node.names]
        else:
            continue
        found |= {m.split(".")[1] for m in modules if m.startswith("apps.") and "." in m}
    return found


def test_import_finder_sees_every_form() -> None:
    source = (
        "import apps.film.models\nfrom apps import fiction\nfrom apps.vault.selectors import x\n"
    )
    assert imported_apps(source) == {"film", "fiction", "vault"}


def test_cross_cutting_apps_import_no_feature_app() -> None:
    violations = [
        f"{path.relative_to(APPS_DIR).as_posix()}: {', '.join(sorted(extra))}"
        for app in CROSS_CUTTING
        for path in (APPS_DIR / app).glob("**/*.py")
        if "tests" not in path.relative_to(APPS_DIR).parts
        for extra in [
            imported_apps(path.read_text(encoding="utf-8"))
            - CROSS_CUTTING_MAY_IMPORT.get(app, set())
            - {app}
        ]
        if extra
    ]
    assert violations == []


def test_markdown_parsers_do_not_import_django() -> None:
    shared_markdown = list((APPS_DIR.parent / "shared" / "markdown").glob("*.py"))
    assert shared_markdown
    for path in [APPS_DIR / "portability" / "markdown.py", *shared_markdown]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules = [
            node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        ] + [
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        ]
        assert all(module.split(".")[0] != "django" for module in modules), path


def test_only_shared_sealing_imports_pyrage() -> None:
    backend = APPS_DIR.parent
    users: set[str] = set()
    for path in backend.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            if any(module.split(".")[0] == "pyrage" for module in modules):
                users.add(path.relative_to(backend).as_posix())
    assert users == {"shared/sealing.py"}


def test_vault_imports_no_other_app() -> None:
    violations = [
        f"{path.relative_to(APPS_DIR).as_posix()}: {', '.join(sorted(extra))}"
        for path in (APPS_DIR / "vault").glob("**/*.py")
        if "tests" not in path.relative_to(APPS_DIR).parts
        for extra in [imported_apps(path.read_text(encoding="utf-8")) - {"vault"}]
        if extra
    ]
    assert violations == []


# Credits and sources point at works by kind strings and through selectors, so the
# dependency only runs work app -> people and film -> fiction (docs/modules/people.md →
# Slice 5): a cycle would make every work app need every other.
FORBIDDEN_APP_IMPORTS = {
    "media": {"location", "knowledge"},  # both show their pictures through `media`
    "finance": {"fiction", "film", "people"},
    "people": {"fiction", "film"},
    "fiction": {"film"},
}


def test_people_imports_no_work_app_and_fiction_no_film() -> None:
    violations = [
        f"{path.relative_to(APPS_DIR).as_posix()}: {', '.join(sorted(found))}"
        for app, forbidden in FORBIDDEN_APP_IMPORTS.items()
        for path in (APPS_DIR / app).glob("**/*.py")
        if "tests" not in path.relative_to(APPS_DIR).parts
        for found in [imported_apps(path.read_text(encoding="utf-8")) & forbidden]
        if found
    ]
    assert violations == []


def test_a_child_row_names_no_entry_but_its_owner() -> None:
    """The rule for the outbox and the conflicts (`vault/selectors/outbox.py`) reads the links
    of entries and records only. A child row with a second link would need a rule of its own:
    a change of its entry would name what may be NSFW."""
    from apps.vault import internal
    from apps.vault.models import Entry

    links = {
        model._meta.label_lower: sum(
            isinstance(field.related_model, type) and issubclass(field.related_model, Entry)
            for field in model._meta.local_concrete_fields
        )
        for model in internal.synced_models()
        if not issubclass(model, Entry) and not internal.has_rev(model)
    }
    assert links
    assert {label: count for label, count in links.items() if count != 1} == {}


# Constraints over several columns whose columns are not one choice, with the reason.
NOT_CHOSEN_TOGETHER: dict[str, str] = {}


def test_the_columns_of_a_constraint_are_chosen_together() -> None:
    """In a conflict the owner picks a side per field (docs/modules/sync.md → Choosing per
    field): columns that one constraint ties would make a version the database refuses."""
    from django.db.models import CheckConstraint, Q

    from apps.sync import hooks
    from apps.vault import internal

    apart, listed = [], set()
    for model in internal.synced_models():
        if not issubclass(model, Entry) and not internal.has_rev(model):
            continue  # a child row: its whole list is one choice
        for constraint in model._meta.constraints:
            if not isinstance(constraint, CheckConstraint):
                continue
            assert isinstance(constraint.condition, Q), constraint.name
            names = constraint.condition.referenced_base_fields
            fields = model._meta.concrete_fields
            columns = {field.attname for field in fields if names & {field.name, field.attname}}
            assert len(columns) == len(names) > 0, constraint.name
            if len(columns) == 1:
                continue
            if constraint.name in NOT_CHOSEN_TOGETHER:
                listed.add(constraint.name)
                continue
            label = model._meta.label_lower
            groups = {hooks.group_of(f"{label}.{column}") for column in columns}
            if len(groups) != 1 or None in groups:
                apart.append(constraint.name)
    assert apart == []
    assert listed == set(NOT_CHOSEN_TOGETHER)


_BY_DATABASE = "what an edit may break here, the database refuses"
_SHIPPED = (
    "a row of the shipped list: its names and whether it is common, with no rule between them"
)
# Kinds of record a mixed version of which no rule of the module has to look at.
NO_EDIT_CHECK = {
    "collection.collection": (
        "a free text and its conditions, one value, with no rule between them; "
        "its mark has `mark_hooks`"
    ),
    "collection.collectionitem": "its two ends never change",
    "feed.article": "its link and site are one choice",
    "fiction.chapter": (
        "its mark and note are one choice, and so are its volume, kind and number; "
        "clashes are checked by the database"
    ),
    "fiction.fiction": "its volumes and count are one choice, and so is its progress",
    "film.episode": (
        "its mark and note are one choice, and so are its season and number; "
        "clashes are checked by the database"
    ),
    "film.film": "no rule over two fields",
    "finance.budget": (
        "every pair of amounts is valid, and taking an old month back out of a backup is the "
        "owner's own choice"
    ),
    "finance.recurringturn": (
        "its state and entry are one choice, and the database checks that an entry belongs "
        "only to a recorded turn"
    ),
    "finance.walletcheck": "never edited; any version is one somebody typed",
    "knowledge.note": "no rule over two fields",
    "location.place": "its address is one choice, and so are its coordinates",
    "media.media": _BY_DATABASE,
    "people.account": _BY_DATABASE,
    "people.credit": "its role and character are one choice; its ends never change",
    "people.platform": _BY_DATABASE,
    "vault.country": _SHIPPED,
    "vault.currency": _SHIPPED,
    "vault.language": _SHIPPED,
    "vault.tag": _BY_DATABASE,
    "vault.workarc": ("its range columns are one choice; clashes are checked by the database"),
}


def test_every_synced_record_has_an_edit_check_or_a_reason() -> None:
    from apps.vault import internal, record_checks

    kinds = {
        model._meta.label_lower
        for model in internal.synced_models()
        if model.__module__.startswith("apps.")
        and (issubclass(model, Entry) or internal.has_rev(model))
    }
    checked = {model._meta.label_lower for model in record_checks._edit_checks}
    assert checked == {
        "vault.entry", "vault.taggroup", "finance.wallet", "finance.ledgerentry",
        "finance.category", "finance.bankmail", "finance.recurring", "feed.source", "people.person",
    }  # fmt: skip
    assert not checked & set(NO_EDIT_CHECK)
    assert checked | set(NO_EDIT_CHECK) == kinds


def test_every_editable_synced_admin_uses_stale_form_mixin() -> None:
    from django.contrib import admin
    from django.test import RequestFactory

    from apps.users.models import User
    from apps.vault import internal
    from apps.vault.admin_kit import StaleFormMixin
    from shared.privacy import REQUEST_MODE_ATTR, PrivacyMode

    request = RequestFactory().get("/admin/")
    request.user = User(is_staff=True, is_superuser=True)
    setattr(request, REQUEST_MODE_ATTR, PrivacyMode.PRIVATE)
    synced = set(internal.synced_models())
    missing = [
        f"{model._meta.label_lower}: {type(model_admin).__name__}"
        for model, model_admin in admin.site._registry.items()
        if model.__module__.startswith("apps.")
        and (internal.has_rev(model) or model in synced)
        and (model_admin.has_change_permission(request) or model_admin.has_add_permission(request))
        and not isinstance(model_admin, StaleFormMixin)
    ]
    assert missing == []


def _walk_api_date_type(
    annotation: Any,
    *,
    field_path: str,
    metadata: tuple[Any, ...],
    seen: frozenset[type[Any]],
) -> tuple[list[str], int]:
    """Return `(violations, valid_count)` for every `date` / `datetime` inside `annotation`."""
    from datetime import date, datetime
    from typing import Annotated, get_args, get_origin

    from pydantic import BaseModel, BeforeValidator

    from shared import api_date

    origin = get_origin(annotation)
    if origin is Annotated:
        inner, *extra = get_args(annotation)
        return _walk_api_date_type(
            inner, field_path=field_path, metadata=(*metadata, *extra), seen=seen
        )
    if isinstance(annotation, type) and issubclass(annotation, date):
        expected_validator = (
            api_date._parse_datetime if issubclass(annotation, datetime) else api_date._parse_date
        )
        if any(
            isinstance(item, BeforeValidator) and item.func is expected_validator
            for item in metadata
        ):
            return [], 1
        return [f"{field_path}: plain {annotation.__name__} (use shared.api_date)"], 0
    if origin is not None:
        violations: list[str] = []
        valid_count = 0
        for arg in get_args(annotation):
            found, ok = _walk_api_date_type(arg, field_path=field_path, metadata=(), seen=seen)
            violations.extend(found)
            valid_count += ok
        return violations, valid_count
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return [], 0
        next_seen = seen | {annotation}
        violations = []
        valid_count = 0
        for name, field_info in annotation.model_fields.items():
            found, ok = _walk_api_date_type(
                field_info.annotation,
                field_path=f"{field_path}.{name}",
                metadata=tuple(field_info.metadata),
                seen=next_seen,
            )
            violations.extend(found)
            valid_count += ok
        return violations, valid_count
    return [], 0


def plain_api_date_fields(ninja_api: Any) -> tuple[list[str], int]:
    """Walk parameters and bodies of every API operation; refuse plain `date` / `datetime`."""
    violations: list[str] = []
    valid_count = 0
    for prefix, router in ninja_api._routers:
        for path, path_view in router.path_operations.items():
            for operation in path_view.operations:
                method = operation.methods[0]
                for model in operation.models:
                    found, ok = _walk_api_date_type(
                        model,
                        field_path=f"{method} {prefix}{path} [{model.__name__}]",
                        metadata=(),
                        seen=frozenset(),
                    )
                    violations.extend(found)
                    valid_count += ok
    return violations, valid_count


def test_api_date_checker_finds_a_plain_date_in_a_list() -> None:
    from datetime import date, datetime

    from ninja import NinjaAPI, Schema
    from pydantic import create_model

    from shared.api_date import ApiDate, ApiDateTime

    nested_in: Any = create_model(
        "NestedIn",
        __base__=Schema,
        plain_days=(list[date], ...),
        plain_moment=(datetime | None, None),
        ok_day=(ApiDate | None, None),
        ok_moments=(list[ApiDateTime], []),
    )
    wrapper_in: Any = create_model("WrapperIn", __base__=Schema, nested=(nested_in, ...))

    sample_api = NinjaAPI()

    def sample_endpoint(request: Any, payload: Any) -> dict[str, str]:
        return {"ok": "yes"}

    sample_endpoint.__annotations__ = {
        "request": Any,
        "payload": wrapper_in,
        "return": dict[str, str],
    }
    sample_api.post("/sample")(sample_endpoint)

    violations, valid_count = plain_api_date_fields(sample_api)
    assert valid_count == 2
    assert len(violations) == 2
    assert any("plain_days" in msg and "use shared.api_date" in msg for msg in violations)
    assert any("plain_moment" in msg and "use shared.api_date" in msg for msg in violations)


def test_every_api_input_date_uses_shared_api_date() -> None:
    from config.api import api

    violations, valid_count = plain_api_date_fields(api)
    assert violations == []
    assert valid_count >= 20
