"""What a bundle carries: one item per changed record (docs/modules/sync.md → Slice 2), and every
record at once (Looking into a backup (S9a)).

Records are read through `vault.internal`, including PRIVATE and trashed rows. The
import allow-list in `pyproject.toml` restricts this module to bundle transfer, sync
selectors (the conflict page, which decides what a mode may see) and the rows it shows, the
child process that reads a backup, the comparison with one (PIN only), and sync tests.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from itertools import batched
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db import connection, transaction
from django.db.models import QuerySet
from django.views.decorators.debug import sensitive_variables

from apps.sync.models import (
    AppliedChange,
    Conflict,
    GiveUp,
    Machine,
    OutgoingBundle,
    ReceivedBundle,
    SyncProblem,
    Tombstone,
    serialize_took,
    took_map,
)
from apps.vault import services as vault
from apps.vault.internal import (
    ENTRY_ENTITY,
    TOMBSTONE,
    OutboxTombstone,
    RecordShapes,
    outbox_history,
    outbox_revs_of,
    outbox_tombstones,
    read_rows,
    record_models,
    record_of,
    unsent_changes,
)
from apps.vault.internal import (
    entry_link as entry_link,
)
from apps.vault.internal import (
    every_record as _every_record,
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


def _attach_took(
    tombstones: list[tuple[dict[str, Any], dict[tuple[str, UUID], set[UUID]]]],
) -> None:
    """Fill `took` on each tombstone item using batched outbox and AppliedChange lookups."""
    by_entity: dict[str, set[UUID]] = {}
    for _, saved in tombstones:
        for dep_entity, dep_id in saved:
            by_entity.setdefault(dep_entity, set()).add(dep_id)
    known: dict[tuple[str, UUID], set[UUID]] = {}
    for dep_entity, ids in by_entity.items():
        for record_id, revs in outbox_revs_of(dep_entity, ids).items():
            known.setdefault((dep_entity, record_id), set()).update(revs)
        for chunk in batched(ids, 500, strict=False):
            rows = AppliedChange.objects.filter(entity=dep_entity, entity_id__in=chunk).values_list(
                "entity_id", "revs"
            )
            for record_id, revs in rows:
                known.setdefault((dep_entity, record_id), set()).update(
                    UUID(str(rev)) for rev in revs
                )
    for item, saved in tombstones:
        expanded = {key: saved_revs | known.get(key, set()) for key, saved_revs in saved.items()}
        item["took"] = serialize_took(expanded)


@sensitive_variables()  # plain records: never on an error page
@transaction.atomic  # the changes and the records read as one consistent state
def pending_items(changes: QuerySet[Any] | Iterable[Any]) -> list[dict[str, Any]]:
    """One item per record from its unsent changes: the first change's base, the last
    change's rev and operation, and the record's state now. A purge always travels (even
    when created and purged before a push); a record gone with another (a cascade) travels
    not at all.

    `changes` is a query not run yet (`vault.internal.unsent_changes()`): it runs here,
    inside the same transaction as the record reads, so no write can slip between them
    and an item's `rev` is always the rev its record carries."""
    by_record: dict[tuple[str, UUID], list[Any]] = {}
    for change in changes:
        by_record.setdefault((change.entity, change.entity_id), []).append(change)
    chains = {key: _chain(unordered) for key, unordered in by_record.items()}
    non_entry_pks: dict[str, list[UUID]] = {}
    tombstone_pks: dict[str, list[UUID]] = {}
    for (entity, entity_id), chain in chains.items():
        if chain[-1].operation == TOMBSTONE:
            tombstone_pks.setdefault(entity, []).append(entity_id)
        elif entity != ENTRY_ENTITY:
            non_entry_pks.setdefault(entity, []).append(entity_id)
    non_entry_rows = {
        entity: read_rows(django_apps.get_model(entity), pks)
        for entity, pks in non_entry_pks.items()
    }
    applied_tombstones: dict[tuple[str, UUID], Tombstone] = {}
    for entity, pks in tombstone_pks.items():
        for chunk in batched(pks, 500, strict=False):
            for applied_row in Tombstone.objects.filter(entity=entity, entity_id__in=chunk):
                applied_tombstones[(entity, applied_row.entity_id)] = applied_row

    shapes = RecordShapes.now()
    items: list[dict[str, Any]] = []
    tombstones: list[tuple[dict[str, Any], dict[tuple[str, UUID], set[UUID]]]] = []
    for (entity, entity_id), chain in chains.items():
        first, last = chain[0], chain[-1]
        tombstone = last.operation == TOMBSTONE
        if tombstone:
            record = None
        elif entity == ENTRY_ENTITY:
            record = record_of(entity, entity_id, shapes)
        else:
            row = non_entry_rows[entity].get(entity_id)
            record = None if row is None else {"model": entity, "row": row}
        if not tombstone and record is None:
            continue  # deleted with a tombstoned record: the other side does the same
        item = {
            "entity": entity,
            "id": str(entity_id),
            "base_rev": None if first.base_rev is None else str(first.base_rev),
            "rev": str(last.rev),
            "earlier_revs": sorted(
                {
                    str(revision)
                    for change in chain
                    for revision in {change.base_rev, change.rev} - {None, first.base_rev, last.rev}
                }
            ),
            "operation": last.operation,
            "record": record,
            "took": None,
        }
        items.append(item)
        if tombstone:
            saved = took_map(last.took)
            applied = applied_tombstones.get((entity, entity_id))
            if applied is not None and applied.rev == last.rev:
                for key, revs in took_map(applied.took).items():
                    saved.setdefault(key, set()).update(revs)
            tombstones.append((item, saved))
    if tombstones:
        _attach_took(tombstones)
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
        resend_tombstones: list[tuple[dict[str, Any], dict[tuple[str, UUID], set[UUID]]]] = []
        for entity, entity_id in sorted(resend):
            built = _resend_item(entity, entity_id, shapes)
            if built is None:
                continue
            item, saved_took = built
            items.append(item)
            if saved_took is not None:
                resend_tombstones.append((item, saved_took))
        if resend_tombstones:
            _attach_took(resend_tombstones)
    return [change.id for change in changes], items


@sensitive_variables()
def _resend_item(
    entity: str, entity_id: UUID, shapes: RecordShapes
) -> tuple[dict[str, Any], dict[tuple[str, UUID], set[UUID]] | None] | None:
    record = record_of(entity, entity_id, shapes)
    history: set[str] = set()
    outbox_tombstone = None
    outbox_tombstones_by_rev: dict[UUID, Any] = {}
    for change in outbox_history(entity, entity_id):
        history.add(str(change.rev))
        if change.base_rev is not None:
            history.add(str(change.base_rev))
        if change.operation == TOMBSTONE:
            if outbox_tombstone is None:
                outbox_tombstone = change
            outbox_tombstones_by_rev.setdefault(change.rev, change)
    rev = record_rev(record)
    saved_took: dict[tuple[str, UUID], set[UUID]] | None = None
    if rev is None:
        # `sync.Tombstone` takes precedence over outbox, matching `apply._here`.
        applied = Tombstone.objects.filter(entity=entity, entity_id=entity_id).first()
        if applied is not None:
            rev = applied.rev
            history.add(str(applied.rev))
            saved_took = took_map(applied.took)
            matching = outbox_tombstones_by_rev.get(applied.rev)
            if matching is not None:
                for key, revs in took_map(matching.took).items():
                    saved_took.setdefault(key, set()).update(revs)
        elif outbox_tombstone is not None:
            rev = outbox_tombstone.rev
            saved_took = took_map(outbox_tombstone.took)
        else:
            return None  # deleted by a cascade that also travels through its owning record
    for revs in AppliedChange.objects.filter(entity=entity, entity_id=entity_id).values_list(
        "revs", flat=True
    ):
        history.update(revs)
    item = {
        "entity": entity,
        "id": str(entity_id),
        "base_rev": None,
        "rev": str(rev),
        "earlier_revs": sorted(history - {str(rev)}),
        "operation": TOMBSTONE if record is None else "upsert",
        "record": record,
        "took": None,
    }
    return item, saved_took


@sensitive_variables()
def recovered_ids(items: Iterable[object]) -> set[UUID]:
    """A crash can leave a written bundle followed by newer local edits. Only mark
    the outbox revisions represented by the bundle, including their predecessors,
    leaving deliberate resends untouched."""
    pending = {
        (change.entity, str(change.entity_id), str(change.rev)): change
        for change in vault.recoverable_unsent_changes()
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


@sensitive_variables()  # these rows can contain PRIVATE values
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
    """A record's full state here now, NSFW or not (the conflict page shows it beside the
    other machine's, once the selector has found that the mode may see it)."""
    return record_reader()(entity, entity_id)


def record_reader() -> Callable[[str, UUID], dict[str, Any] | None]:
    """`current_record` for many records: how a record is put together is worked out once."""
    return partial(record_of, shapes=RecordShapes.now())


def every_record() -> Iterator[tuple[str, UUID, dict[str, Any]]]:
    """Every record of this database, NSFW and trashed too, with its kind and id."""
    return _every_record(RecordShapes.now())


def record_ids() -> dict[str, set[UUID]]:
    """The ids of every kind of record whose table this database has: one that an older app made
    may lack some."""
    tables = set(connection.introspection.table_names())
    return {
        entity: set(model._base_manager.values_list("pk", flat=True))
        for entity, model in record_models().items()
        if model._meta.db_table in tables
    }


def record_rev(record: dict[str, Any] | None) -> UUID | None:
    """The rev a record carries (None for an absent one)."""
    if record is None:
        return None
    rev: UUID = record["entry"]["rev"] if "entry" in record else record["row"]["rev"]
    return rev


OWN_DELETE_WAIT = timedelta(days=30)


class _OwnState(StrEnum):
    WAITING = "waiting"
    FINAL = "final"
    REPLACED = "replaced"


def _own_tombstone_state(
    sent_at: datetime | None,
    bundle: int | None,
    *,
    waiting_bundles: Collection[int],
    waiting_from: int | None,
    cutoff: datetime,
) -> _OwnState:
    if sent_at is None:
        return _OwnState.WAITING
    if bundle is None:
        return _OwnState.REPLACED
    if (
        bundle in waiting_bundles
        or (waiting_from is not None and bundle >= waiting_from)
        or sent_at > cutoff
    ):
        return _OwnState.WAITING
    return _OwnState.FINAL


@sensitive_variables()
def _record_present(entity: str, entity_id: UUID) -> bool:
    return current_record(entity, entity_id) is not None


def _select_deleted_ids(
    entity: str,
    wanted: set[UUID],
    *,
    open_conflicts: set[tuple[str, UUID]],
    own_rows: list[OutboxTombstone],
    received_rows: list[tuple[str, UUID, UUID, Any]],
    own_blocked: bool,
    waiting_bundles: set[int],
    waiting_from: int | None,
    cutoff: datetime,
    is_present: Callable[[str, UUID], bool],
) -> set[UUID]:
    """Pure decision for `deleted_ids`: received deletes count at once; own deletes count only
    when no sync problem or unapplied bundle waits, at least one own delete qualifies as final,
    and no own tombstone naming the id (or the record whose delete took it) still waits."""
    candidates = {pk for pk in wanted if (entity, pk) not in open_conflicts}
    if not candidates:
        return set()
    own_triples = {(row.entity, row.entity_id, row.rev) for row in own_rows}
    found: set[UUID] = set()
    for owner_entity, owner_id, rev, took in received_rows:
        if (owner_entity, owner_id, rev) in own_triples:
            continue
        if owner_entity == entity and owner_id in candidates:
            found.add(owner_id)
        if (owner_entity, owner_id) in open_conflicts:
            continue
        hits = [
            dep_id
            for dep_entity, dep_id in took_map(took)
            if dep_entity == entity and dep_id in candidates and dep_id not in found
        ]
        if hits and not is_present(owner_entity, owner_id):
            found.update(hits)

    remaining = candidates - found
    if not remaining or own_blocked:
        return found

    own_waiting: set[UUID] = set()
    own_waiting_owners: set[tuple[str, UUID]] = set()
    own_final_direct: set[UUID] = set()
    own_final_took_owners: list[tuple[str, UUID, list[UUID]]] = []
    for row in own_rows:
        state = _own_tombstone_state(
            row.sent_at,
            row.bundle,
            waiting_bundles=waiting_bundles,
            waiting_from=waiting_from,
            cutoff=cutoff,
        )
        if state is _OwnState.REPLACED:
            continue
        if state is _OwnState.WAITING:
            own_waiting_owners.add((row.entity, row.entity_id))
        direct_hit = row.entity == entity and row.entity_id in remaining
        took_hits = [
            dep_id
            for dep_entity, dep_id in took_map(row.took)
            if dep_entity == entity and dep_id in remaining
        ]
        if not direct_hit and not took_hits:
            continue
        if state is _OwnState.WAITING:
            if direct_hit:
                own_waiting.add(row.entity_id)
            own_waiting.update(took_hits)
        else:
            if direct_hit:
                own_final_direct.add(row.entity_id)
            if took_hits and (row.entity, row.entity_id) not in open_conflicts:
                own_final_took_owners.append((row.entity, row.entity_id, took_hits))

    found.update(own_final_direct - own_waiting)
    for owner_entity, owner_id, took_hits in own_final_took_owners:
        if (owner_entity, owner_id) in own_waiting_owners:
            continue
        eligible = [pk for pk in took_hits if pk not in own_waiting and pk not in found]
        if eligible and not is_present(owner_entity, owner_id):
            found.update(eligible)
    return found


def deleted_ids(entity: str, ids: Iterable[UUID], *, now: datetime) -> set[UUID]:
    """Which of `ids` of `entity` have a final delete, either directly or in `took` of an
    absent record's final delete, with no open conflict on the id or on that record."""
    wanted = set(ids)
    if not wanted:
        return set()
    with transaction.atomic():
        open_conflicts = set(
            Conflict.objects.filter(closed_at__isnull=True).values_list("entity", "entity_id")
        )
        own_rows = outbox_tombstones()
        received_rows = list(Tombstone.objects.values_list("entity", "entity_id", "rev", "took"))
        own_blocked = (
            SyncProblem.objects.exists()
            or ReceivedBundle.objects.filter(applied_at__isnull=True).exists()
        )
        waiting_bundles = set(OutgoingBundle.objects.values_list("sequence", flat=True))
        own_name = Machine.objects.values_list("name", flat=True).first()
        waiting_from = (
            None
            if own_name is None
            else GiveUp.objects.filter(machine=own_name, before_sequence__isnull=True)
            .values_list("from_sequence", flat=True)
            .first()
        )
        present_cache: dict[tuple[str, UUID], bool] = {}

        def is_present(owner_entity: str, owner_id: UUID) -> bool:
            key = (owner_entity, owner_id)
            if key not in present_cache:
                present_cache[key] = _record_present(owner_entity, owner_id)
            return present_cache[key]

        return _select_deleted_ids(
            entity,
            wanted,
            open_conflicts=open_conflicts,
            own_rows=own_rows,
            received_rows=received_rows,
            own_blocked=own_blocked,
            waiting_bundles=waiting_bundles,
            waiting_from=waiting_from,
            cutoff=now - OWN_DELETE_WAIT,
            is_present=is_present,
        )
