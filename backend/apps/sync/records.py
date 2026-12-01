"""What a change carries: the full state of a record (docs/modules/sync.md → Slices 1-2).

Records are read from the models themselves, by the record table's rules, so every
column of every synced model travels and a module added later is carried with no code
here (a test fails if a model fits no rule):
- an entry (`vault.entry`): the `Entry` row, its kind's module row (a story, a person…)
  and its children, the rows of models that link to an entry and have no `rev` (names,
  tag links, episodes, follow decisions);
- any other model with a `rev` (tags, platforms, links, reference rows): its own row.

This is the internal read scope (docs/privacy.md → Writes in PUBLIC mode): every row,
PRIVATE and trashed ones too, never through `api`, `admin` or a mode-aware selector.
`sync` reads models through Django's app registry and imports no feature app.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db import models

from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, SyncOperation

# Models that never travel, with the reason in the record table (tests/test_outbox_complete).
NOT_SYNCED = frozenset({"users.user", "vault.syncchange", "sync.machine"})


def _ours(model: type[models.Model]) -> bool:
    return model.__module__.startswith("apps.")


def _has_rev(model: type[models.Model]) -> bool:
    return any(field.name == "rev" for field in model._meta.concrete_fields)


def entry_link(model: type[models.Model]) -> str | None:
    """The column naming the entry a child row belongs to (its first link to an entry)."""
    for field in model._meta.concrete_fields:
        related = field.related_model
        if field.many_to_one and isinstance(related, type) and issubclass(related, Entry):
            return field.attname
    return None


def synced_models() -> list[type[models.Model]]:
    return [
        m for m in django_apps.get_models() if _ours(m) and m._meta.label_lower not in NOT_SYNCED
    ]


def _module_models() -> dict[str, type[models.Model]]:
    """Each entry kind's module model ("fiction.fiction" → Fiction)."""
    return {
        m._meta.label_lower: m for m in synced_models() if issubclass(m, Entry) and m is not Entry
    }


def _child_models() -> list[tuple[type[models.Model], str]]:
    found = []
    for model in synced_models():
        link = entry_link(model)
        if not issubclass(model, Entry) and not _has_rev(model) and link is not None:
            found.append((model, link))
    return found


def columns(model: type[models.Model]) -> set[str]:
    return {field.attname for field in model._meta.local_concrete_fields}


def read_row(model: type[models.Model], pk: Any) -> dict[str, Any] | None:
    """Every column of one row, as stored (no visibility filter: the internal scope)."""
    found: dict[str, Any] | None = (
        model._base_manager.filter(pk=pk).values(*sorted(columns(model))).first()
    )
    return found


def _entry_record(entry_id: Any) -> dict[str, Any] | None:
    entry = read_row(Entry, entry_id)
    if entry is None:
        return None
    module_model = _module_models().get(entry["kind"])
    module = None if module_model is None else read_row(module_model, entry_id)
    children = {
        model._meta.label_lower: list(
            model._base_manager.filter(**{link: entry_id})
            .order_by("pk")
            .values(*sorted(columns(model)))
        )
        for model, link in _child_models()
    }
    return {
        "entry": entry,
        "module": None if module is None else {"model": entry["kind"], "row": module},
        "children": {label: rows for label, rows in children.items() if rows},
    }


def record_of(entity: str, entity_id: Any) -> dict[str, Any] | None:
    """A record's full state now, or None when it is gone."""
    if entity == ENTRY_ENTITY:
        return _entry_record(entity_id)
    row = read_row(django_apps.get_model(entity), entity_id)
    return None if row is None else {"model": entity, "row": row}


def rows_of(record: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Every row a record holds, by model label."""
    if record is None:
        return {}
    if "entry" not in record:
        return {record["model"]: [record["row"]]}
    rows = {ENTRY_ENTITY: [record["entry"]], **record["children"]}
    if record["module"] is not None:
        rows[record["module"]["model"]] = [record["module"]["row"]]
    return rows


def pending_items(changes: Iterable[SyncChange]) -> list[dict[str, Any]]:
    """One item per record from its unsent changes: the first change's base, the last
    change's rev and operation, and the record's state now. A record made and deleted
    before sending, or gone with another (a cascade), travels not at all."""
    by_record: dict[tuple[str, UUID], list[SyncChange]] = {}
    for change in sorted(changes, key=lambda c: c.id):
        by_record.setdefault((change.entity, change.entity_id), []).append(change)
    items = []
    for (entity, entity_id), chain in by_record.items():
        first, last = chain[0], chain[-1]
        tombstone = last.operation == SyncOperation.TOMBSTONE
        if tombstone and first.base_rev is None:
            continue  # never seen by the other machine
        record = None if tombstone else record_of(entity, entity_id)
        if not tombstone and record is None:
            continue  # deleted with a tombstoned record: the other side does the same
        items.append(
            {
                "entity": entity,
                "id": str(entity_id),
                "base_rev": None if first.base_rev is None else str(first.base_rev),
                "rev": str(last.rev),
                "operation": last.operation,
                "record": record,
            }
        )
    return items


def encode(value: object) -> object:
    """JSON for values Django stores: ids and decimals as text, times as ISO 8601."""
    if isinstance(value, UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(type(value).__name__)
