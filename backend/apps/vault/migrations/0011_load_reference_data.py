"""Countries, languages and currencies from `reference_data.json` (docs/modules/vault.md
→ Slice 8 → Loading).

Data migration, approved by the owner with the spec (2026-11-26). Insert-only, with the
fixed ids in the file, so both machines create the same rows and a second run changes
nothing. The reverse removes the loaded rows; once a module points at a row (PROTECT),
reversing fails on purpose instead of losing that link. The loader works on whatever
model classes it is given (`apps.get_model`), never the app's models or services.
"""

from typing import Any

from django.db import migrations

from apps.vault.reference_loader import delete_loaded, insert_missing

MODELS = {"countries": "Country", "languages": "Language", "currencies": "Currency"}


def _models(apps: Any) -> dict[str, Any]:
    return {table: apps.get_model("vault", name) for table, name in MODELS.items()}


def load(apps: Any, schema_editor: Any) -> None:
    insert_missing(_models(apps))


def unload(apps: Any, schema_editor: Any) -> None:
    delete_loaded(_models(apps))


class Migration(migrations.Migration):
    dependencies = [("vault", "0010_reference_data_models")]

    operations = [migrations.RunPython(load, unload)]
