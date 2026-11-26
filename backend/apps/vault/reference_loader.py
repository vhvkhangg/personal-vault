"""Load `reference_data.json` (docs/modules/vault.md → Slice 8 → Loading).

Plain functions over the model classes they are given, so the data migration can pass
`apps.get_model(...)` and the service the real models. Insert-only: a row whose code is
already there is never changed, so the owner's renames and "common" marks stay.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

DATA_FILE = Path(__file__).resolve().parent / "reference_data.json"
TABLES = ("countries", "languages", "currencies")


def read_rows() -> dict[str, list[dict[str, Any]]]:
    data: dict[str, list[dict[str, Any]]] = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return {table: data[table] for table in TABLES}


def insert_missing(
    models_by_table: dict[str, Any], rows_by_table: dict[str, list[dict[str, Any]]]
) -> None:
    """Insert every row whose code the table does not have yet, with its fixed id.

    Only keys that are fields of the given model are used: the data migration passes the
    model as it was then, and the file may since have gained keys for later fields.
    """
    for table, rows in rows_by_table.items():
        model = models_by_table[table]
        fields = {field.name for field in model._meta.concrete_fields} - {"id"}
        present = set(model.objects.values_list("code", flat=True))
        model.objects.bulk_create(
            model(**{key: value for key, value in row.items() if key in fields}, id=UUID(row["id"]))
            for row in rows
            if row["code"] not in present
        )
