"""Apply the shipped list with live or historical Django models."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from django.db import transaction

from shared.text import normalize_name, vietnamese_sort_key

DATA_FILE = Path(__file__).with_name("admin_units.json")
PREFIXES = ("Tỉnh ", "Thành phố ", "Phường ", "Xã ", "Đặc khu ")


def read_units() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return data


def _short_name(name: str) -> str:
    return next((name[len(prefix) :] for prefix in PREFIXES if name.startswith(prefix)), name)


def _apply(model: Any, rows: list[dict[str, Any]], using: str) -> dict[str, UUID]:
    manager = model.objects.using(using)
    by_code = {unit.code: unit for unit in manager.all()}
    new, changed = [], []
    by_position = sorted(
        rows, key=lambda row: (
            vietnamese_sort_key(_short_name(row["name"])), row["name"], row["code"],
        ),
    )  # fmt: skip
    revision_fields: set[str] = set()
    for position, row in enumerate(by_position, start=1):
        fields = {
            "name": row["name"], "short_name": _short_name(row["name"]),
            "position": position, "closed": row["closed"],
        }  # fmt: skip
        if "province_id" in row:
            fields.update(normalized=normalize_name(row["name"]), province_id=row["province_id"])
        code = row["code"]
        if code not in by_code:
            unit = model(id=UUID(row["id"]), code=code, **fields)
            by_code[code] = unit
            new.append(unit)
        else:
            unit = by_code[code]
            updates = {key: value for key, value in fields.items() if getattr(unit, key) != value}
            if updates:
                for key, value in updates.items():
                    setattr(unit, key, value)
                revision_fields.update(updates)
                changed.append(unit)
    manager.bulk_create(new)
    if changed:
        manager.bulk_update(changed, sorted(revision_fields))
    return {code: unit.pk for code, unit in by_code.items()}


def apply_units(
    province_model: Any, ward_model: Any, units: dict[str, Any], *, using: str = "default"
) -> None:
    with transaction.atomic(using=using):
        provinces = _apply(province_model, units["provinces"], using)
        wards = [{**row, "province_id": provinces[row["province"]]} for row in units["wards"]]
        _apply(ward_model, wards, using)
