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
from django.db.models import Exists, OuterRef, Q, QuerySet

from apps.vault.adapters import old_unsent_revs as old_unsent_revs
from apps.vault.dependents import Dependent, deleted_dependents
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, SyncOperation
from apps.vault.received_records import was_received, was_restored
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


def _deliberate_resends() -> Q:
    """Unsent rows whose record and rev already have a sent row: only a push claims them."""
    has_sent = SyncChange.objects.filter(
        entity=OuterRef("entity"),
        entity_id=OuterRef("entity_id"),
        rev=OuterRef("rev"),
        sent_at__isnull=False,
    )
    return Q(Exists(has_sent), sent_at__isnull=True)


def recoverable_unsent_changes() -> QuerySet[SyncChange]:
    """Unsent outbox rows a received own bundle may claim (excluding deliberate resends)."""
    return (
        SyncChange.objects.filter(sent_at__isnull=True)
        .exclude(_deliberate_resends())
        .order_by("id")
    )


def _merge_took_entries(
    first: list[dict[str, str]] | None, second: list[dict[str, str]]
) -> list[dict[str, str]]:
    seen = {(entry["entity"], entry["id"], entry["rev"]) for entry in (*(first or ()), *second)}
    return [{"entity": e, "id": i, "rev": r} for e, i, r in sorted(seen)]


@transaction.atomic
def record_sent_change(
    entity: str,
    entity_id: UUID,
    *,
    base_rev: UUID | None,
    rev: UUID,
    operation: SyncOperation,
    sent_at: datetime,
    bundle: int,
    took: list[dict[str, str]] | None = None,
) -> bool:
    """Ensure one sent outbox row for this record and rev at the newest own bundle,
    leaving any deliberate resend untouched.

    Returns True when a missing row was created, False when an existing row was kept.
    """
    if operation == SyncOperation.TOMBSTONE and took is None:
        raise ValueError("tombstone change requires a took list")
    saved_took = took if operation == SyncOperation.TOMBSTONE else None
    existing = SyncChange.objects.filter(entity=entity, entity_id=entity_id, rev=rev).exclude(
        _deliberate_resends()
    )
    if existing.exists():
        existing.filter(Q(bundle__isnull=True) | Q(bundle__lt=bundle)).update(bundle=bundle)
        existing.filter(sent_at__isnull=True).update(sent_at=sent_at)
        if saved_took is not None:
            for row in existing:
                merged = _merge_took_entries(row.took, saved_took)
                if row.took != merged:
                    SyncChange.objects.filter(pk=row.pk).update(took=merged)
        return False
    SyncChange.objects.create(
        entity=entity,
        entity_id=entity_id,
        base_rev=base_rev,
        rev=rev,
        operation=operation,
        sent_at=sent_at,
        bundle=bundle,
        took=saved_took,
    )
    return True


def record_tombstone(entity: str, entity_id: UUID, *, base_rev: UUID | None) -> None:
    """The record is deleted for good; its children and links go with it on both sides."""
    SyncChange.objects.create(
        entity=entity,
        entity_id=entity_id,
        base_rev=base_rev,
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        took=Dependent.as_took(deleted_dependents(entity, entity_id)),
    )


@transaction.atomic  # a row and its change together, whoever calls it
def insert_record(row: SyncedRow, *, rev: UUID | None = None) -> None:
    """Insert a new synced row (not an entry) with a fresh rev, and record it.

    `rev` is only for a deterministic rev from `shared.ids.next_rev`; it is used only when
    this machine never wrote and never received a change of that id and was never restored
    from a backup (a restored machine has forgotten earlier writes and received changes),
    so a record made again after a delete never carries a version the other machine has
    already passed.
    """
    entity = entity_of(row)
    if (
        rev is None
        or SyncChange.objects.filter(entity=entity, entity_id=row.pk).exists()
        or was_received(entity, row.pk)
        or was_restored()
    ):
        row.rev = new_id()
    else:
        row.rev = rev
    row.save(force_insert=True)
    record_change(entity, row.pk, base_rev=None, rev=row.rev)


@transaction.atomic
def insert_worked_out(row: SyncedRow, *, rev: UUID) -> None:
    """Insert a new synced row with a worked-out `rev`, even on a machine restored from a backup.

    Only for `BankMail` and its transactions (docs/modules/budgets-repeats-mail.md → Two
    machines): safe because a mail is never deleted and a transaction brought back gets a new
    id (`round` + 1), so an old version sent again after a restore is recognised as already
    passed and the newer one comes back. Still falls back to a fresh rev when this machine
    has a known own change, applied change or conflict for this exact id.
    """
    entity = entity_of(row)
    if SyncChange.objects.filter(entity=entity, entity_id=row.pk).exists() or was_received(
        entity, row.pk
    ):
        row.rev = new_id()
    else:
        row.rev = rev
    row.save(force_insert=True)
    record_change(entity, row.pk, base_rev=None, rev=row.rev)


@transaction.atomic
def save_record(row: SyncedRow, *, fields: Iterable[str], rev: UUID | None = None) -> None:
    """Save changed `fields` of a synced row (not an entry) with a new rev, and record it.

    `rev` is only for a deterministic rev from `shared.ids.next_rev`, never for an ordinary
    edit: sync treats two records with the same rev as equal.
    """
    base = row.rev
    row.rev = new_id() if rev is None else rev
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
    took: list[dict[str, str]] | None = None,
) -> None:
    """A change based on the other machine's rev of the record, not this machine's previous
    one (docs/modules/sync.md → Slice 5): a resolved conflict (base = the incoming rev), or
    a record sent again because the other machine's delete removed it (base = none), so
    the other machine applies it by the usual rule. It carries the record's whole state, so
    the record's changes not sent yet go with it (marked sent now)."""
    if operation == SyncOperation.TOMBSTONE and took is None:
        raise ValueError("tombstone resolution requires a took list")
    saved_took = took if operation == SyncOperation.TOMBSTONE else None
    SyncChange.objects.filter(entity=entity, entity_id=entity_id, sent_at__isnull=True).update(
        sent_at=now
    )
    SyncChange.objects.create(
        entity=entity,
        entity_id=entity_id,
        base_rev=base_rev,
        rev=rev,
        operation=operation,
        took=saved_took,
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


@transaction.atomic
def mark_revs_sent(
    entity: str,
    entity_id: UUID,
    revs: Iterable[UUID],
    *,
    at: datetime,
    bundle: int | None,
) -> None:
    """Mark unsent rows of this record whose rev is in `revs` as sent."""
    covered = list(revs)
    for start in range(0, len(covered), MARK_SENT_CHUNK):
        chunk = covered[start : start + MARK_SENT_CHUNK]
        SyncChange.objects.filter(
            entity=entity,
            entity_id=entity_id,
            rev__in=chunk,
            sent_at__isnull=True,
        ).update(sent_at=at, bundle=bundle)


@transaction.atomic
def mark_bundle_delivered(bundle: int, *, at: datetime) -> None:
    """Record when `bundle` reached `PV-Sync` on the outbox rows it carried."""
    SyncChange.objects.filter(bundle=bundle).update(sent_at=at)


def move_sent_changes(*, first: int, bundle: int, at: datetime) -> None:
    """Point the carried changes at the newer bundle that replaces their files, restarting
    their delivery time from `at`."""
    SyncChange.objects.filter(bundle__gte=first, bundle__lt=bundle).update(
        bundle=bundle, sent_at=at
    )


def records_carried_since(first: int) -> set[tuple[str, UUID]]:
    return set(
        SyncChange.objects.filter(bundle__gte=first).values_list("entity", "entity_id").distinct()
    )
