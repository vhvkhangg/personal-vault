"""Countries, languages and currencies from `reference_data.json` (docs/modules/vault.md
→ Slice 8 → Loading).

Data migration, approved by the owner with the spec (2026-11-26). Insert-only, with the
fixed ids in the file, so both machines create the same rows and a second run changes
nothing. It reads the current file, and the loader keeps only the fields the model had
at 0010, so later fields in the file never break it. No reverse step: undoing 0010
drops the tables, and undoing this alone has nothing worth removing.
"""

from typing import Any

from django.db import migrations

from apps.vault.reference_loader import insert_missing, read_rows

MODELS = {"countries": "Country", "languages": "Language", "currencies": "Currency"}


def load(apps: Any, schema_editor: Any) -> None:
    models = {table: apps.get_model("vault", name) for table, name in MODELS.items()}
    insert_missing(models, read_rows())


class Migration(migrations.Migration):
    dependencies = [("vault", "0010_reference_data_models")]

    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
