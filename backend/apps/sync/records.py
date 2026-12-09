"""What a bundle carries: one item per changed record (docs/modules/sync.md → Slice 2).

The records themselves are read through `vault.internal` (every row, PRIVATE and trashed
ones too: full sync), the one read scope that sees everything. Only the push that seals
them in a bundle may import this module (an import-linter contract), so no admin page,
endpoint or other app can show what it returns.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from contextlib import suppress
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import QuerySet
from django.views.decorators.debug import sensitive_variables

from apps.sync.models import AppliedChange, Tombstone
from apps.vault.internal import (
    ENTRY_ENTITY,
    TOMBSTONE,
    RecordShapes,
    outbox_history,
    record_of,
    unsent_changes,
)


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


@sensitive_variables()  # plain records: never on an error page
@transaction.atomic  # the changes and the records read as one consistent state
def pending_items(changes: QuerySet[Any] | Iterable[Any]) -> list[dict[str, Any]]:
    """One item per record from its unsent changes: the first change's base, the last
    change's rev and operation, and the record's state now. A record made and deleted
    before sending, or gone with another (a cascade), travels not at all.

    `changes` is a query not run yet (`vault.internal.unsent_changes()`): it runs here,
    inside the same transaction as the record reads, so no write can slip between them
    and an item's `rev` is always the rev its record carries."""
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
                "earlier_revs": sorted(
                    {
                        str(revision)
                        for change in chain
                        for revision in {change.base_rev, change.rev}
                        - {None, first.base_rev, last.rev}
                    }
                ),
                "operation": last.operation,
                "record": record,
            }
        )
    return items


@sensitive_variables()
@transaction.atomic
def unsent_items(
    *,
    resend: Collection[tuple[str, UUID]] = (),
) -> tuple[list[UUID], list[dict[str, Any]]]:
    """The unsent changes' ids and their items, read as one state: the push marks exactly
    these ids sent, never a change written after this read."""
    changes = list(unsent_changes())
    items = pending_items(c for c in changes if (c.entity, c.entity_id) not in resend)
    if resend:
        shapes = RecordShapes.now()
        for entity, entity_id in sorted(resend):
            item = _resend_item(entity, entity_id, shapes)
            if item is not None:
                items.append(item)
    return [change.id for change in changes], items


@sensitive_variables()
def _resend_item(entity: str, entity_id: UUID, shapes: RecordShapes) -> dict[str, Any] | None:
    record = record_of(entity, entity_id, shapes)
    history: set[str] = set()
    tombstone = None
    for change in outbox_history(entity, entity_id):
        history.add(str(change.rev))
        if change.base_rev is not None:
            history.add(str(change.base_rev))
        if tombstone is None and change.operation == TOMBSTONE:
            tombstone = change.rev
    rev = record_rev(record)
    if rev is None:
        rev = (
            tombstone
            or Tombstone.objects.filter(entity=entity, entity_id=entity_id)
            .values_list("rev", flat=True)
            .first()
        )
        if rev is None:
            return None  # deleted by a cascade that also travels through its owning record
    for revs in AppliedChange.objects.filter(entity=entity, entity_id=entity_id).values_list(
        "revs", flat=True
    ):
        history.update(revs)
    return {
        "entity": entity,
        "id": str(entity_id),
        "base_rev": None,
        "rev": str(rev),
        "earlier_revs": sorted(history - {str(rev)}),
        "operation": TOMBSTONE if record is None else "upsert",
        "record": record,
    }


@sensitive_variables()
def carried_entry_ids(items: Iterable[object]) -> set[UUID]:
    """The entry IDs named by a bundle, including tombstones."""
    ids: set[UUID] = set()
    for item in items:
        if not isinstance(item, dict) or item.get("entity") != ENTRY_ENTITY:
            continue
        identifier = item.get("id")
        if isinstance(identifier, str):
            with suppress(ValueError):
                ids.add(UUID(identifier))
    return ids


@sensitive_variables()
def recovered_ids(items: Iterable[object]) -> set[UUID]:
    """A crash can leave a written bundle followed by newer local edits. Only mark
    the outbox revisions represented by the bundle, including their predecessors."""
    pending = {
        (change.entity, str(change.entity_id), str(change.rev)): change
        for change in unsent_changes()
    }
    recovered: set[UUID] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        entity, identifier, revision = item.get("entity"), item.get("id"), item.get("rev")
        if not (
            isinstance(entity, str) and isinstance(identifier, str) and isinstance(revision, str)
        ):
            continue
        earlier = item.get("earlier_revs")
        revisions = [revision, *(earlier if isinstance(earlier, list) else [])]
        for start in revisions:
            if not isinstance(start, str):
                continue
            key = entity, identifier, start
            while (change := pending.pop(key, None)) is not None:
                recovered.add(change.id)
                key = entity, identifier, str(change.base_rev)
    return recovered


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


@sensitive_variables()
def current_record(entity: str, entity_id: UUID) -> dict[str, Any] | None:
    """A record's full state here now (the conflict page shows it beside the other
    machine's; admin is PRIVATE-only)."""
    return record_of(entity, entity_id, RecordShapes.now())


def record_rev(record: dict[str, Any] | None) -> UUID | None:
    """The rev a record carries (None for an absent one)."""
    if record is None:
        return None
    rev: UUID = record["entry"]["rev"] if "entry" in record else record["row"]["rev"]
    return rev
