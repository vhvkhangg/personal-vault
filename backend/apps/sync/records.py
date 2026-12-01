"""What a bundle carries: one item per changed record (docs/modules/sync.md → Slice 2).

The records themselves are read through `vault.internal` (every row, PRIVATE and trashed
ones too: full sync), the one read scope that sees everything. Only the push that seals
them in a bundle may import this module (an import-linter contract), so no admin page,
endpoint or other app can show what it returns.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from django.db import transaction

from apps.vault.internal import RecordShapes, record_of

ENTRY = "vault.entry"
TOMBSTONE = "tombstone"


def _chain(changes: list[Any]) -> list[Any]:
    """A record's changes in write order, following base_rev → rev (ids order them only
    within one process); falls back to id order if the links do not form one chain."""
    by_id = sorted(changes, key=lambda c: c.id)
    by_base = {c.base_rev: c for c in by_id}
    revs = {c.rev for c in by_id}
    starts = [c for c in by_id if c.base_rev not in revs]
    if len(starts) != 1 or len(by_base) != len(by_id):
        return by_id
    chain: list[Any] = []
    current = starts[0]
    while current is not None and len(chain) < len(by_id):
        chain.append(current)
        current = by_base.get(current.rev)
    return chain if len(chain) == len(by_id) else by_id


@transaction.atomic  # the changes and the records read as one consistent state
def pending_items(changes: Iterable[Any]) -> list[dict[str, Any]]:
    """One item per record from its unsent changes: the first change's base, the last
    change's rev and operation, and the record's state now. A record made and deleted
    before sending, or gone with another (a cascade), travels not at all.

    Called inside one transaction, so no write can slip between reading the changes and
    reading the records: an item's `rev` is always the rev its record carries."""
    by_record: dict[tuple[str, UUID], list[Any]] = {}
    for change in changes:
        by_record.setdefault((change.entity, change.entity_id), []).append(change)
    shapes = RecordShapes.now()
    items = []
    for (entity, entity_id), unordered in by_record.items():
        chain = _chain(unordered)
        first, last = chain[0], chain[-1]
        tombstone = last.operation == TOMBSTONE
        if tombstone and first.base_rev is None:
            continue  # never seen by the other machine
        record = None if tombstone else record_of(entity, entity_id, shapes)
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


def rows_of(record: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Every row a record holds, by model label."""
    if record is None:
        return {}
    if "entry" not in record:
        return {record["model"]: [record["row"]]}
    rows = {ENTRY: [record["entry"]], **record["children"]}
    if record["module"] is not None:
        rows[record["module"]["model"]] = [record["module"]["row"]]
    return rows
