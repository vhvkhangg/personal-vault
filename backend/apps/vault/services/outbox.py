"""The outbox: one change per write, in the writer's transaction (docs/modules/sync.md →
Slice 1). Pattern: Unit of Work — a record and its change are saved together or not at all.

Entries record through `create_entry` / `save_with_stamp` (core); other synced records
(tags, platforms, links, reference rows) save through `insert_record`, `save_record` and
`delete_record` here, which give the row a new `rev` and record the change. A change holds
ids and revs only, never a field value.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, ClassVar, Protocol
from uuid import UUID

from django.db import transaction

from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, SyncOperation
from shared.ids import new_id


class SyncedRow(Protocol):
    """A model row with a sync revision: an entry, or a tag, platform, link…"""

    pk: Any
    rev: UUID
    _meta: ClassVar[Any]

    def save(self, *args: Any, **kwargs: Any) -> None: ...
    def delete(self, *args: Any, **kwargs: Any) -> Any: ...


def entity_of(row: SyncedRow) -> str:
    """The record type a change names: every entry kind is one type, `vault.entry`."""
    return ENTRY_ENTITY if isinstance(row, Entry) else str(row._meta.label_lower)


def record_change(entity: str, entity_id: UUID, *, base_rev: UUID | None, rev: UUID) -> None:
    SyncChange.objects.create(
        entity=entity,
        entity_id=entity_id,
        base_rev=base_rev,
        rev=rev,
        operation=SyncOperation.UPSERT,
    )


def record_tombstone(entity: str, entity_id: UUID, *, base_rev: UUID | None) -> None:
    """The record is deleted for good; its children and links go with it on both sides."""
    SyncChange.objects.create(
        entity=entity,
        entity_id=entity_id,
        base_rev=base_rev,
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
    )


@transaction.atomic  # a row and its change together, whoever calls it
def insert_record(row: SyncedRow) -> None:
    """Insert a new synced row (not an entry) with a fresh rev, and record it."""
    row.rev = new_id()
    row.save(force_insert=True)
    record_change(entity_of(row), row.pk, base_rev=None, rev=row.rev)


@transaction.atomic
def save_record(row: SyncedRow, *, fields: Iterable[str]) -> None:
    """Save changed `fields` of a synced row (not an entry) with a new rev, and record it."""
    base = row.rev
    row.rev = new_id()
    row.save(update_fields=[*fields, "rev"])
    record_change(entity_of(row), row.pk, base_rev=base, rev=row.rev)


@transaction.atomic
def delete_record(row: SyncedRow) -> None:
    """Delete a synced row (an entry too) and record its tombstone first."""
    record_tombstone(entity_of(row), row.pk, base_rev=row.rev)
    row.delete()


@transaction.atomic
def record_resolution(
    entity: str,
    entity_id: UUID,
    *,
    base_rev: UUID | None,
    rev: UUID,
    operation: SyncOperation,
    now: datetime,
) -> None:
    """A change based on the other machine's rev of the record, not this machine's previous
    one (docs/modules/sync.md → Slice 5): a resolved conflict (base = the incoming rev), or
    a record sent again because the other machine's delete removed it (base = none), so
    the other machine applies it by the usual rule. It carries the record's whole state, so
    the record's changes not sent yet go with it (marked sent now)."""
    SyncChange.objects.filter(entity=entity, entity_id=entity_id, sent_at__isnull=True).update(
        sent_at=now
    )
    SyncChange.objects.create(
        entity=entity, entity_id=entity_id, base_rev=base_rev, rev=rev, operation=operation
    )


MARK_SENT_CHUNK = 500  # well under SQLite's limit of parameters per statement


@transaction.atomic
def mark_sent(change_ids: Iterable[UUID], *, at: datetime, bundle: int | None) -> None:
    """Mark exactly these changes sent (the ones sealed in a bundle), never a change
    written since: that one waits for the next push."""
    ids = list(change_ids)
    for start in range(0, len(ids), MARK_SENT_CHUNK):
        chunk = ids[start : start + MARK_SENT_CHUNK]
        SyncChange.objects.filter(id__in=chunk, sent_at__isnull=True).update(
            sent_at=at, bundle=bundle
        )


def move_sent_changes(*, first: int, bundle: int) -> None:
    """Point the carried changes at the newer bundle that replaces their files."""
    SyncChange.objects.filter(bundle__gte=first, bundle__lt=bundle).update(bundle=bundle)


def records_carried_since(first: int) -> set[tuple[str, UUID]]:
    return set(
        SyncChange.objects.filter(bundle__gte=first).values_list("entity", "entity_id").distinct()
    )
