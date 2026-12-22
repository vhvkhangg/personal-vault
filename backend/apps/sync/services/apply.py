"""Apply received bundles (docs/modules/sync.md → Slice 4).

Each machine's received bundles are applied in sequence order. Each bundle's transaction
records its outcome and enforces any verified hides from waiting bundles. Each item
follows the rule table (docs/sync-backup.md → Pull and apply): applied
when it is based on what this machine has, skipped when this machine already has it, and
otherwise kept as a conflict. Outbox changes record settled own items as sent (so a later
resend carries them), carry inherited hides the sender's version did not honour (slice 9),
or recover dependents lost through a peer's earlier deletion (slice 5).

The bundles hold every record, PRIVATE ones too: the functions that hold them hide
their locals from Django's error reports (honoured when DEBUG is off, as in real use).
Logs carry machine names, numbers and ids only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from functools import partial
from itertools import batched
from typing import Any
from uuid import UUID

from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, bundle, selectors
from apps.sync.models import (
    Conflict,
    ConflictClosed,
    ConflictKind,
    Machine,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
    Tombstone,
    hide_key,
    merge_hides,
    merge_took,
    outbox_took,
    parse_hide_key,
)
from apps.sync.services.lost import (
    apply_taken_hides,
    note_send_back,
    record_applied_change,
    settle_taken_hides,
)
from apps.sync.services.secrets import folder_errors, load_keys
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.replica import (
    Prepared,
    RefusedRecord,
    Shapes,
    confirmed_received_hide,
    current_shapes,
    delete_received,
    dependents,
    hide_as_there,
    hide_entry,
    is_hideable,
    link_exists,
    local_rev,
    outbox_ancestors,
    prepare_received,
    received_hide,
    record_model,
    restamp,
    stamp_pending_hide,
    without_links,
    write_received,
)
from shared.ids import new_id
from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.apply")

UPSERT, TOMBSTONE = "upsert", "tombstone"


class CannotApply(Exception):
    """This bundle cannot be applied: its file is gone or it holds what this app refuses."""


class _Outcome(StrEnum):
    APPLY = "apply"
    SKIP = "skip"
    CONFLICT = "conflict"
    STALE = "stale"


class _BundleOutcome(StrEnum):
    APPLIED = "applied"
    SKIPPED = "skipped"
    WAITING = "waiting"
    HELD_FOR_SLOT = "held_for_slot"


@dataclass
class _Item:
    """One incoming change, checked: what it is, its rows, and what to do with it."""

    raw: dict[str, Any] = field(repr=False)  # as it arrived (the JSON kept in a conflict)
    entity: str
    entity_id: UUID
    base: UUID | None
    rev: UUID
    earlier: frozenset[UUID]
    operation: str
    prepared: Prepared | None  # None for a tombstone
    took: dict[tuple[str, UUID], frozenset[UUID]] = field(default_factory=dict, repr=False)
    to_write: Prepared | None = None
    own_sequence: int | None = None
    outcome: _Outcome = _Outcome.SKIP
    kind: ConflictKind | None = None
    local_rev: UUID | None = None
    conflict: Conflict | None = None  # the open conflict on its record, if any
    continues_held: bool = False


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise RefusedRecord
    try:
        return UUID(value)
    except ValueError:
        raise RefusedRecord from None


@sensitive_variables()
def _check_took(raw_took: object, *, operation: str) -> dict[tuple[str, UUID], frozenset[UUID]]:
    if operation == UPSERT:
        if raw_took is not None:
            raise RefusedRecord
        return {}
    if not isinstance(raw_took, list):
        raise RefusedRecord
    parsed: dict[tuple[str, UUID], frozenset[UUID]] = {}
    for entry in raw_took:
        if not isinstance(entry, dict) or set(entry) != {"entity", "id", "revs"}:
            raise RefusedRecord
        dep_entity = entry["entity"]
        if not isinstance(dep_entity, str):
            raise RefusedRecord
        record_model(dep_entity)  # exact synced record entity name
        dep_id = _uuid(entry["id"])
        raw_revs = entry["revs"]
        if not isinstance(raw_revs, list) or not raw_revs:
            raise RefusedRecord
        revs = frozenset(_uuid(value) for value in raw_revs)
        key = (dep_entity, dep_id)
        if key in parsed:
            raise RefusedRecord
        parsed[key] = revs
    return parsed


@sensitive_variables()
def _check(raw: object, shapes: Shapes) -> _Item:
    """An item of a bundle, checked against this app, or RefusedRecord."""
    if not isinstance(raw, dict) or set(raw) != {
        "entity", "id", "base_rev", "rev", "earlier_revs", "operation", "record", "took"
    }:  # fmt: skip
        raise RefusedRecord
    entity, operation = raw["entity"], raw["operation"]
    if not isinstance(entity, str) or operation not in (UPSERT, TOMBSTONE):
        raise RefusedRecord
    record_model(entity)  # a record type this app syncs
    entity_id, rev = _uuid(raw["id"]), _uuid(raw["rev"])
    base = None if raw["base_rev"] is None else _uuid(raw["base_rev"])
    if not isinstance(raw["earlier_revs"], list):
        raise RefusedRecord
    earlier = frozenset(_uuid(value) for value in raw["earlier_revs"])
    took = _check_took(raw["took"], operation=operation)
    if operation == TOMBSTONE:
        if raw["record"] is not None:
            raise RefusedRecord
        prepared = None
    else:
        prepared = prepare_received(entity, entity_id, rev, raw["record"], shapes)
    return _Item(
        raw, entity, entity_id, base, rev, earlier, operation, prepared,
        took=took, to_write=prepared,
    )  # fmt: skip


@sensitive_variables()
def _check_held(conflict: Conflict, shapes: Shapes) -> _Item:
    raw = conflict.incoming_item()
    raw.pop("_written_ms", None)  # rows stored before S1
    raw.setdefault("earlier_revs", [])  # rows stored before bundle format v2
    if "took" not in raw:  # rows stored before bundle format v3
        raw["took"] = [] if raw.get("operation") == TOMBSTONE else None
    return _check(raw, shapes)


def deleted_here(entity: str, entity_id: UUID) -> bool:
    """Absent here with a known deletion: its tombstone in the outbox, or one applied.
    A record type that never syncs (such as a reference ward) is not deleted here."""
    try:
        present, rev = local_rev(entity, entity_id)
    except RefusedRecord:
        return False
    if present:
        return False
    return rev is not None or Tombstone.objects.filter(entity=entity, entity_id=entity_id).exists()


def _here(item: _Item) -> tuple[bool, UUID | None]:
    """(present, rev) of the record on this machine; a record deleted by an applied
    bundle has the rev of that tombstone."""
    present, rev = local_rev(item.entity, item.entity_id)
    if not present:
        applied = Tombstone.objects.filter(entity=item.entity, entity_id=item.entity_id).first()
        if applied is not None:
            rev = applied.rev
    return present, rev


@sensitive_variables()
def _same_held_own(
    conflict: Conflict | None,
    item: _Item,
    *,
    machine: str,
    own: str | None,
    saved: dict[str, Any] | None = None,
) -> bool:
    if conflict is None or machine != own or conflict.machine != own:
        return False
    incoming = conflict.incoming_item() if saved is None else saved
    return bool(str(item.rev) == incoming["rev"])


@sensitive_variables()
def _hide_rank(prepared: Prepared) -> int:
    nsfw = confirmed_received_hide(prepared)
    return 0 if nsfw is None else 2 if nsfw else 1


@sensitive_variables()
def _merge_same_held_own(
    item: _Item, conflict: Conflict, saved: dict[str, Any], shapes: Shapes
) -> None:
    if item.prepared is None:
        return
    try:
        held = _check_held(conflict, shapes)
    except RefusedRecord:
        held = None
    if (
        held is not None
        and held.prepared is not None
        and _hide_rank(held.prepared) > _hide_rank(item.prepared)
    ):
        item.prepared = held.prepared
        item.raw = dict(item.raw, record=held.raw["record"])
    held_revs = {UUID(rev) for rev in saved.get("earlier_revs", [])}
    if saved["base_rev"] is not None:
        held_revs.add(UUID(saved["base_rev"]))
    merged = (item.earlier | held_revs) - {item.base, item.rev}
    if merged != item.earlier:
        item.earlier = frozenset(merged)
        item.raw = dict(item.raw, earlier_revs=sorted(map(str, item.earlier)))


@sensitive_variables()
def _decide(
    item: _Item,
    *,
    machine: str,
    sequence: int,
    own: str | None,
    shapes: Shapes,
    bundle_hides: Collection[str] = (),
) -> None:
    """The rule table, for one item."""
    item.own_sequence = sequence if machine == own else None
    item.conflict = Conflict.objects.filter(
        entity=item.entity, entity_id=item.entity_id, closed_at__isnull=True
    ).first()
    conflict = item.conflict
    saved = None if conflict is None else conflict.incoming_item()
    if saved is not None and item.base is not None and str(item.base) == saved["rev"]:
        # A later change to a record already waiting: it continues the waiting one, so
        # it is judged from where that one started (as several changes travel as one).
        stored = saved["base_rev"]
        item.earlier |= {item.base} | frozenset(UUID(rev) for rev in saved.get("earlier_revs", []))
        item.base = None if stored is None else UUID(stored)
        item.raw = dict(item.raw, base_rev=stored, earlier_revs=sorted(map(str, item.earlier)))
        item.continues_held = True
    same_held_own = _same_held_own(conflict, item, machine=machine, own=own, saved=saved)
    if same_held_own and conflict is not None and saved is not None:
        _merge_same_held_own(item, conflict, saved, shapes)
    present, here = _here(item)
    item.local_rev = here
    if item.rev == here:
        item.outcome = _Outcome.SKIP
        return
    peer_hides_item = machine != own and (
        hide_key(item.entity, item.entity_id) in bundle_hides
        or (item.prepared is not None and confirmed_received_hide(item.prepared) is not None)
    )
    ancestors = (
        outbox_ancestors(item.entity, item.entity_id, rev=here)
        if not peer_hides_item and here is not None and item.base != here
        else set()
    )
    if item.rev in ancestors:
        item.outcome = _Outcome.STALE
        return
    based_here = item.base == here or (here is not None and here in item.earlier)
    if item.operation == UPSERT and based_here:
        item.outcome = _Outcome.APPLY
    elif item.operation == UPSERT:
        item.outcome, item.kind = (
            _Outcome.CONFLICT,
            (
                ConflictKind.BOTH_EDITED
                if present
                else ConflictKind.DELETED_HERE
                if here is not None
                else ConflictKind.NEVER_HERE
            ),
        )
    elif (
        not present
        and here is None
        and machine == own
        and (
            item.base is not None
            or (same_held_own and saved is not None and saved["base_rev"] is not None)
        )
    ):
        _hold(item, ConflictKind.NEVER_HERE)  # even a delete may await a peer's creation
    elif not present:
        item.outcome = _Outcome.SKIP  # deleted on both machines, or never here
    elif based_here:
        item.outcome = _Outcome.APPLY
    else:
        item.outcome, item.kind = _Outcome.CONFLICT, ConflictKind.DELETED_THERE


def _hold(item: _Item, kind: ConflictKind) -> None:
    item.outcome, item.kind = _Outcome.CONFLICT, kind


@sensitive_variables()
def open_upsert_conflicts() -> frozenset[tuple[str, UUID]]:
    """Records that currently have an open conflict holding an incoming upsert."""
    return frozenset(
        (conflict.entity, conflict.entity_id)
        for conflict in Conflict.objects.filter(closed_at__isnull=True)
        .only("entity", "entity_id", "incoming")
        .iterator()
        if conflict.incoming_item().get("operation") == UPSERT
    )


def _hold_missing_links(items: list[_Item], *, open_upserts: frozenset[tuple[str, UUID]]) -> None:
    """Hold back every item that points at a record this machine will not have after
    the bundle (not here and not written by it, or deleted by it), except peer records
    whose missing links are all deleted here (with no incoming upsert waiting) and only
    emptied by that delete."""
    for item in items:
        item.to_write = item.prepared
    changed = True
    while changed:
        changed = False
        applying = [i for i in items if i.outcome == _Outcome.APPLY]
        written = {(i.entity, i.entity_id) for i in applying if i.operation == UPSERT}
        deleted = {(i.entity, i.entity_id) for i in applying if i.operation == TOMBSTONE}
        waiting_upserts = open_upserts | {
            (i.entity, i.entity_id)
            for i in items
            if i.outcome == _Outcome.CONFLICT and i.operation == UPSERT
        }
        for item in applying:
            if item.prepared is None:
                continue
            missing = frozenset(
                link
                for link in item.prepared.links
                if (link.entity, link.pk) not in written
                and ((link.entity, link.pk) in deleted or not link_exists(link))
            )
            if not missing:
                item.to_write = item.prepared
                continue
            if (
                item.own_sequence is None
                and all(
                    (link.entity, link.pk) not in deleted
                    and (link.entity, link.pk) not in waiting_upserts
                    and deleted_here(link.entity, link.pk)
                    for link in missing
                )
                and (cut := without_links(item.prepared, missing)) is not None
            ):
                item.to_write = cut
                continue
            _hold(item, ConflictKind.MISSING_LINK)
            changed = True


# A record held back only until something here changes is retried after every apply;
# once it applies, its conflict closes this way.
_CLOSED_WHEN_APPLIED = {
    ConflictKind.MISSING_LINK: ConflictClosed.APPLIED,
    ConflictKind.CLASH: ConflictClosed.APPLIED_AFTER_CLASH,
}


class _Clash(Exception):
    def __init__(self, item: _Item, kind: ConflictKind = ConflictKind.CLASH) -> None:
        self.item = item
        self.kind = kind


@sensitive_variables()
def _write_all(items: list[_Item], *, now: datetime) -> None:
    """Write the items to apply; the first one that breaks a rule enforced here (a
    unique name, a protected link, or a delete with new-here records) raises _Clash
    after undoing its own savepoint."""
    for item in items:
        if item.outcome != _Outcome.APPLY:
            continue
        try:
            with transaction.atomic():
                if item.to_write is None:
                    would_delete = vault_selectors.deleted_dependents(
                        item.entity, item.entity_id, mode=PrivacyMode.PRIVATE
                    )
                    new_here = selectors.new_here_dependents(
                        item.entity,
                        item.entity_id,
                        item.took,
                        own_sequence=item.own_sequence,
                        mode=PrivacyMode.PRIVATE,
                        dependents=would_delete,
                    )
                    if new_here:
                        raise _Clash(item, ConflictKind.DELETED_WITH_NEW)
                    took_here = {(dep.entity, dep.entity_id): (dep.rev,) for dep in would_delete}
                    merged_took = merge_took(took_here, item.took)
                    delete_received(item.entity, item.entity_id)
                    Tombstone.objects.update_or_create(
                        entity=item.entity,
                        entity_id=item.entity_id,
                        defaults={"rev": item.rev, "deleted_at": now, "took": merged_took},
                    )
                else:
                    write_received(item.to_write)
                    Tombstone.objects.filter(entity=item.entity, entity_id=item.entity_id).delete()
        except IntegrityError, ProtectedError, RestrictedError:
            raise _Clash(item) from None


@sensitive_variables()
def _apply_items(items: list[_Item], *, now: datetime) -> None:
    """Write what applies; a clash is held back and the rest written again, so no item
    is left half-applied or pointing at a held one."""
    order, deferred = list(items), set()
    open_upserts = (
        open_upsert_conflicts()
        if any(
            item.outcome == _Outcome.APPLY and item.prepared is not None and item.prepared.links
            for item in order
        )
        else frozenset()
    )
    while True:
        _hold_missing_links(order, open_upserts=open_upserts)
        try:
            with transaction.atomic():
                _write_all(order, now=now)
            return
        except _Clash as clash:
            if id(clash.item) in deferred:
                _hold(clash.item, clash.kind)
            else:
                # Items come in the order of each record's first change, not of what
                # depends on what (a rename that frees a name, a move off a platform
                # being deleted): try it once more after every other item.
                deferred.add(id(clash.item))
                order.remove(clash.item)
                order.append(clash.item)


def _mark_took_revs_sent(took: dict[tuple[str, UUID], frozenset[UUID]], *, at: datetime) -> None:
    by_entity: dict[str, list[UUID]] = {}
    for dep_entity, dep_id in took:
        by_entity.setdefault(dep_entity, []).append(dep_id)
    matched: list[UUID] = []
    unsent = vault_selectors.list_changes(mode=PrivacyMode.PRIVATE).filter(sent_at__isnull=True)
    for dep_entity, ids in by_entity.items():
        for chunk in batched(ids, 500, strict=False):
            rows = (
                unsent.filter(entity=dep_entity, entity_id__in=chunk)
                .order_by()
                .values_list("id", "entity_id", "rev")
            )
            for change_id, dep_id, rev in rows:
                if rev in took[(dep_entity, dep_id)]:
                    matched.append(change_id)
    if matched:
        vault.mark_sent(matched, at=at, bundle=None)


@sensitive_variables()
def close_took_conflicts(
    took: Mapping[tuple[str, UUID], Collection[UUID]], *, now: datetime
) -> None:
    """Close every open conflict of a listed record that is absent here and whose held
    rev is in its `revs`."""
    by_entity: dict[str, list[UUID]] = {}
    for dep_entity, dep_id in took:
        by_entity.setdefault(dep_entity, []).append(dep_id)
    to_close: list[UUID] = []
    for dep_entity, ids in by_entity.items():
        try:
            model = record_model(dep_entity)
        except RefusedRecord:
            continue
        for chunk in batched(ids, 500, strict=False):
            conflicts = list(
                Conflict.objects.filter(
                    entity=dep_entity,
                    entity_id__in=chunk,
                    closed_at__isnull=True,
                )
            )
            if not conflicts:
                continue
            present = set(
                model._base_manager.filter(pk__in=[c.entity_id for c in conflicts])
                .order_by()
                .values_list("pk", flat=True)
            )
            for conflict in conflicts:
                if conflict.entity_id in present:
                    continue
                held_rev = UUID(conflict.incoming_item()["rev"])
                if held_rev in took[(dep_entity, conflict.entity_id)]:
                    to_close.append(conflict.pk)
    if to_close:
        Conflict.objects.filter(pk__in=to_close).update(
            closed_at=now, closed_how=ConflictClosed.RESOLVED_THERE
        )


@sensitive_variables()
def _record_outcome(
    item: _Item, *, machine: str, sequence: int, now: datetime, own: str | None,
    applied_as: ConflictClosed = ConflictClosed.RESOLVED_THERE,
) -> None:  # fmt: skip
    if item.outcome == _Outcome.CONFLICT and item.kind is not None:
        if (
            item.conflict is not None
            and item.operation == TOMBSTONE
            and _same_held_own(item.conflict, item, machine=machine, own=own)
        ):
            Conflict.objects.filter(pk=item.conflict.pk).update(
                kind=item.kind,
                local_rev=item.local_rev,
                sequence=max(item.conflict.sequence, sequence),
            )
        else:
            fields = {"kind": item.kind, "machine": machine, "sequence": sequence,
                      "local_rev": item.local_rev, "incoming": json.dumps(item.raw)}  # fmt: skip
            if item.conflict is None:
                Conflict.objects.create(
                    entity=item.entity, entity_id=item.entity_id, detected_at=now, **fields
                )
            else:
                Conflict.objects.filter(pk=item.conflict.pk).update(**fields)
        if item.prepared is not None:
            hide_as_there(item.prepared)  # a hide never waits for the owner
        else:
            hide_entry(item.entity, item.entity_id)  # deleted there: sensitivity unknown
        return
    predecessors = {
        rev for rev in (item.base, *item.earlier) if rev is not None and rev != item.rev
    }
    vault.mark_revs_sent(
        item.entity,
        item.entity_id,
        predecessors,
        at=now,
        bundle=sequence if machine == own else None,
    )
    if machine == own:
        if vault.record_sent_change(
            item.entity,
            item.entity_id,
            base_rev=item.base,
            rev=item.rev,
            operation=vault.SyncOperation(item.operation),
            sent_at=now,
            bundle=sequence,
            took=outbox_took(item.took) if item.operation == TOMBSTONE else None,
        ):
            record_applied_change(
                machine=machine,
                sequence=sequence,
                entity=item.entity,
                entity_id=item.entity_id,
                revisions=(item.base, *item.earlier, item.rev),
            )
    elif item.outcome == _Outcome.APPLY:
        record_applied_change(
            machine=machine,
            sequence=sequence,
            entity=item.entity,
            entity_id=item.entity_id,
            revisions=(item.base, *item.earlier, item.rev),
        )
    if item.outcome == _Outcome.STALE:
        return
    if machine == own and item.operation == TOMBSTONE and item.took:
        _mark_took_revs_sent(item.took, at=now)
    if (
        machine == own
        and item.outcome == _Outcome.SKIP
        and item.prepared is not None
        and item.rev == item.local_rev
    ):
        hide_as_there(item.prepared)  # a hide can travel with an unchanged rev
    if (
        item.operation == TOMBSTONE
        and item.outcome == _Outcome.SKIP
        and (item.local_rev is not None or item.conflict is not None)
    ):
        # Deleted on both machines, or closed an open conflict of its record: remember it
        # so a restore based on it applies and links to the deleted record can be cut.
        existing = Tombstone.objects.filter(entity=item.entity, entity_id=item.entity_id).first()
        base_took = existing.took if existing is not None and existing.rev == item.rev else None
        Tombstone.objects.update_or_create(
            entity=item.entity,
            entity_id=item.entity_id,
            defaults={
                "rev": item.rev,
                "deleted_at": now,
                "took": merge_took(base_took, item.took),
            },
        )
    if item.operation == TOMBSTONE and item.took:
        close_took_conflicts(item.took, now=now)
    if item.conflict is not None:  # applied or already here: nothing waits any more
        kind = ConflictKind(item.conflict.kind)
        how = ConflictClosed.RESOLVED_THERE
        if item.outcome == _Outcome.APPLY and str(item.rev) == item.conflict.incoming_item()["rev"]:
            how = _CLOSED_WHEN_APPLIED.get(kind, applied_as)  # the held version itself
        Conflict.objects.filter(pk=item.conflict.pk).update(closed_at=now, closed_how=how)
        if (
            kind in (ConflictKind.DELETED_THERE, ConflictKind.DELETED_WITH_NEW)
            and item.outcome == _Outcome.APPLY
            and item.operation == UPSERT
        ):
            # The other machine deleted it, then brought it back by resolving: what its
            # delete removed by the cascade alone travels again from here.
            resend_dependents(item.entity, item.entity_id, now=now)


def resend_dependents(entity: str, entity_id: UUID, *, now: datetime) -> None:
    """Send again what the other machine's delete of this record changed through the
    cascade alone (docs/modules/sync.md → Slice 5): a record deleted with it travels as
    new (base none: the other machine has neither it nor a tombstone for it); a record
    whose link to it was set to null, or an entry that lost a child row, travels with a
    new rev from the one both machines share."""
    for dependent in dependents(entity, entity_id):
        if dependent.gone_there:
            # Deleted on the other machine: its sensitivity there is unknown (fail closed).
            hide_entry(dependent.entity, dependent.entity_id)
            vault.record_resolution(dependent.entity, dependent.entity_id, base_rev=None,
                                    rev=dependent.rev, operation=vault.SyncOperation.UPSERT,
                                    now=now)  # fmt: skip
            continue
        rev = new_id()
        restamp(dependent.entity, dependent.entity_id, rev=rev)
        vault.record_change(dependent.entity, dependent.entity_id, base_rev=dependent.rev,
                            rev=rev)  # fmt: skip


@sensitive_variables()
def _read_bundle(
    received: ReceivedBundle, *, folder: adapters.SyncFolder, secret: str
) -> bundle.Bundle:
    name = bundle.bundle_file_name(received.machine, received.sequence)
    try:
        opened = bundle.read_bundle(folder.read(name), secret=secret)
        if (opened.machine, opened.sequence) != (received.machine, received.sequence):
            raise CannotApply
    except OSError, bundle.BundleError:
        raise CannotApply from None
    return opened


@sensitive_variables()
def _read_items(
    received: ReceivedBundle, *, folder: adapters.SyncFolder, secret: str, shapes: Shapes
) -> tuple[bundle.Bundle, list[_Item]]:
    opened = _read_bundle(received, folder=folder, secret=secret)
    return opened, _checked_items(opened, shapes=shapes)


def _check_created_at(created_at: str) -> None:
    try:
        if datetime.fromisoformat(created_at).utcoffset() is None:
            raise CannotApply
    except ValueError:
        raise CannotApply from None


@sensitive_variables()
def _checked_items(opened: bundle.Bundle, *, shapes: Shapes) -> list[_Item]:
    _check_created_at(opened.created_at)
    try:
        return [_check(raw, shapes) for raw in opened.changes]
    except RefusedRecord, ValueError:
        raise CannotApply from None


@sensitive_variables()
def _checked_changes(opened: bundle.Bundle) -> Iterator[_Item]:
    shapes = current_shapes()
    for raw in opened.changes:
        try:
            yield _check(raw, shapes)
        except RefusedRecord, ValueError:
            continue  # The apply step will report the refused bundle.


@sensitive_variables()
def verified_own_hides(opened: bundle.Bundle) -> dict[str, bool]:
    """Read checked upsert hides from this machine's own bundles.

    Own tombstones are excluded: turning an own delete into a local hide during a
    give-up would clash with the peer's send-back.
    """
    hides: dict[str, bool] = {}
    for item in _checked_changes(opened):
        if item.prepared is not None:
            nsfw = received_hide(item.prepared)
            if nsfw is not None:
                hides = merge_hides(hides, {hide_key(item.entity, item.entity_id): nsfw})
    return hides


@sensitive_variables()
def verified_hides(opened: bundle.Bundle) -> dict[str, bool]:
    """Read checked hides from a peer bundle, including tombstones of hideable types."""
    hides: dict[str, bool] = {}
    for item in _checked_changes(opened):
        if item.prepared is not None:
            nsfw = received_hide(item.prepared)
            if nsfw is not None:
                hides = merge_hides(hides, {hide_key(item.entity, item.entity_id): nsfw})
        elif is_hideable(item.entity):
            hides = merge_hides(hides, {hide_key(item.entity, item.entity_id): False})
    return hides


@sensitive_variables()
def _apply_bundle(
    received: ReceivedBundle, *, folder: adapters.SyncFolder, secret: str, now: datetime,
    own: str | None,
) -> _BundleOutcome:  # fmt: skip
    return _apply_bundle_with(
        received, _shares_replay_conflict, folder=folder, secret=secret, now=now, own=own
    )


@sensitive_variables()
def _apply_bundle_taking_slot(
    received: ReceivedBundle, *, folder: adapters.SyncFolder, secret: str, now: datetime,
    own: str | None,
) -> _BundleOutcome:  # fmt: skip
    return _apply_bundle_with(
        received, partial(_shares_peer_replay_conflict, own=own),
        folder=folder, secret=secret, now=now, own=own,
    )  # fmt: skip


@sensitive_variables()
def _settle_bundle_hides(items: list[_Item], taken: dict[str, bool]) -> dict[str, bool]:
    if not taken:
        return {}
    honoured = set()
    for item in items:
        identifier = hide_key(item.entity, item.entity_id)
        if item.prepared is None or identifier not in taken:
            continue
        nsfw = confirmed_received_hide(item.prepared)
        if nsfw is not None and (nsfw or not taken[identifier]):
            honoured.add(identifier)
    return settle_taken_hides(taken, honoured=honoured)


@sensitive_variables()
def _apply_bundle_with(
    received: ReceivedBundle, shares_slot: Callable[[_Item], bool], *,
    folder: adapters.SyncFolder, secret: str, now: datetime, own: str | None,
) -> _BundleOutcome:  # fmt: skip
    with transaction.atomic():
        # Checked again inside the transaction (it holds the write lock): two syncs at
        # once never apply a bundle twice.
        received = ReceivedBundle.objects.get(pk=received.pk)
        if received.applied_at is not None:
            return _BundleOutcome.SKIPPED
        shapes = current_shapes()
        opened, items = _read_items(received, folder=folder, secret=secret, shapes=shapes)
        for item in items:
            _decide(
                item,
                machine=received.machine,
                sequence=received.sequence,
                own=own,
                shapes=shapes,
                bundle_hides=received.pending_hides,
            )
        protected = [item for item in items if shares_slot(item)] if received.machine == own else []
        if protected:
            # Sibling revisions cannot both occupy the same conflict slot. Decide
            # before recording any outcome, including clashes discovered during writes.
            with transaction.atomic():
                _apply_items(items, now=now)
                if any(item.outcome == _Outcome.CONFLICT for item in protected):
                    transaction.set_rollback(True)
                    return _BundleOutcome.HELD_FOR_SLOT
        else:
            _apply_items(items, now=now)
        for item in items:
            if (
                received.machine != own and item.outcome == _Outcome.CONFLICT
                and item.conflict is not None and item.conflict.machine == own
                and _shares_replay_conflict(item)
            ):  # fmt: skip
                # The peer can resolve both revisions. Keep the own slot here and
                # honor any hide without delaying the rest of the peer's stream.
                if item.prepared is not None:
                    hide_as_there(item.prepared)
                else:
                    hide_entry(item.entity, item.entity_id)
                continue
            _preserve_held_successor(item, machine=received.machine, own=own, shapes=shapes)
            _record_outcome(item, machine=received.machine, sequence=received.sequence,
                            now=now, own=own)  # fmt: skip
        if received.machine != own and opened.gives_up is not None:
            note_send_back(received.machine, first=opened.gives_up, before=received.sequence)
        received.applied_at = now
        received.pending_hides = _settle_bundle_hides(items, received.taken_hides)
        received.taken_hides = {}
        received.save(update_fields=["applied_at", "pending_hides", "taken_hides"])
        enforce_pending_hides()
    return _BundleOutcome.APPLIED


@sensitive_variables()
def _shares_replay_conflict(item: _Item) -> bool:
    """Reserve the open conflict for its current revision until a prerequisite arrives."""
    return (
        item.conflict is not None
        and not item.continues_held
        and str(item.rev) != item.conflict.incoming_item()["rev"]
    )


@sensitive_variables()
def _shares_peer_replay_conflict(item: _Item, *, own: str | None) -> bool:
    """Only an earlier own change may give up its slot to a later own change."""
    held = item.conflict
    return held is not None and held.machine != own and _shares_replay_conflict(item)


@sensitive_variables()
def _preserve_held_successor(item: _Item, *, machine: str, own: str | None, shapes: Shapes) -> None:
    held = item.conflict
    if held is None or item.continues_held or item.outcome not in (_Outcome.APPLY, _Outcome.SKIP):
        return
    saved = held.incoming_item()
    if str(item.rev) == saved["rev"]:
        return
    if saved["base_rev"] != str(item.rev) and own not in (machine, held.machine):
        return
    item.conflict = None  # this revision does not replace the held revision
    if item.outcome != _Outcome.APPLY:
        return
    # Keep the held revision's hide in the transaction that writes its older base.
    try:
        successor = _check_held(held, shapes)
    except RefusedRecord:
        hide_entry(held.entity, held.entity_id)
    else:
        if successor.prepared is not None:
            hide_as_there(successor.prepared)
        else:
            hide_entry(held.entity, held.entity_id)


def _waiting_by_machine(own: str | None) -> Iterator[tuple[str, list[ReceivedBundle]]]:
    waiting = ReceivedBundle.objects.filter(applied_at__isnull=True).order_by("machine", "sequence")
    by_machine: dict[str, list[ReceivedBundle]] = {}
    for received in waiting:
        by_machine.setdefault(received.machine, []).append(received)
    if own is not None and own in by_machine:
        yield own, by_machine.pop(own)
    yield from by_machine.items()


@sensitive_variables()
def apply_received(*, now: datetime) -> int:
    """Replay own history first, then apply peer bundles in separate transactions."""
    loaded = load_keys()
    with folder_errors():
        folder = adapters.sync_folder()
    if loaded is None or folder is None:
        return 0
    secret = loaded.ring
    own = Machine.objects.values_list("name", flat=True).first()
    applied = 0
    scanned: set[UUID] = set()
    tried_taking_slot: set[UUID] = set()
    _try_retry_held(now=now)
    while True:
        count, replay_waiting, held_for_slot = _apply_waiting(
            _waiting_by_machine(own), folder=folder, secret=secret, own=own, now=now,
            scanned=scanned,
        )  # fmt: skip
        applied += count
        if not replay_waiting:
            break
        if count:
            continue
        if held_for_slot is None or held_for_slot.pk in tried_taking_slot:
            break
        # Nothing else can free the slot this round. Keep the newest own conflict.
        tried_taking_slot.add(held_for_slot.pk)
        try:
            outcome = _apply_bundle_taking_slot(
                held_for_slot, folder=folder, secret=secret, now=now, own=own
            )
        except CannotApply, DatabaseError:
            logger.warning(
                "bundle %s-%s not applied", held_for_slot.machine, held_for_slot.sequence
            )
            continue
        if outcome == _BundleOutcome.HELD_FOR_SLOT:
            break  # The peer's conflict still holds the slot and nothing has applied.
        SyncProblem.objects.filter(
            machine=held_for_slot.machine, sequence=held_for_slot.sequence,
            kind=ProblemKind.CANNOT_APPLY,
        ).delete()  # fmt: skip
        if outcome == _BundleOutcome.APPLIED:
            applied += 1
            _try_retry_held(now=now)
    return applied


@sensitive_variables()
def _apply_waiting(
    batches: Iterable[tuple[str, list[ReceivedBundle]]],
    *,
    folder: adapters.SyncFolder,
    secret: str,
    own: str | None,
    now: datetime,
    scanned: set[UUID],
) -> tuple[int, bool, ReceivedBundle | None]:
    applied = 0
    replay_waiting = False
    held_for_slot = None
    for machine, waiting in batches:
        for index, received in enumerate(waiting):
            try:
                outcome = _apply_bundle(received, folder=folder, secret=secret, now=now, own=own)
            except CannotApply, DatabaseError:
                outcome = _BundleOutcome.WAITING
                logger.warning("bundle %s-%s not applied", machine, received.sequence)
            if outcome in (_BundleOutcome.WAITING, _BundleOutcome.HELD_FOR_SLOT):
                replay_waiting = True
                if outcome == _BundleOutcome.HELD_FOR_SLOT and machine == own:
                    held_for_slot = received
                SyncProblem.objects.update_or_create(
                    machine=machine,
                    defaults={"kind": ProblemKind.CANNOT_APPLY, "sequence": received.sequence,
                              "seen_at": now},
                )  # fmt: skip
                _hide_from_waiting(
                    waiting[index:], folder=folder, secret=secret, scanned=scanned, own=own
                )
                break
            if outcome == _BundleOutcome.APPLIED:
                applied += 1
                _try_retry_held(now=now)
        else:
            SyncProblem.objects.filter(machine=machine, kind=ProblemKind.CANNOT_APPLY).delete()
    return applied, replay_waiting, held_for_slot


@sensitive_variables()
def _hide_from_waiting(
    waiting: list[ReceivedBundle], *, folder: adapters.SyncFolder, secret: str,
    scanned: set[UUID], own: str | None,
) -> None:  # fmt: skip
    unread = [received for received in waiting if received.pk not in scanned]
    if not unread:
        return
    # Receipt already saved peer hides. Enforce them before opening later files.
    with transaction.atomic():
        enforce_pending_hides()
    for received in unread:
        scanned.add(received.pk)
        try:
            read_hides = verified_own_hides if received.machine == own else verified_hides
            found = read_hides(_read_bundle(received, folder=folder, secret=secret))
            if not found:
                continue
            with transaction.atomic():
                row = ReceivedBundle.objects.filter(pk=received.pk, applied_at__isnull=True)
                saved = row.values_list("pending_hides", flat=True).first()
                if saved is None:
                    continue
                merged = merge_hides(saved, found)
                if merged != saved:
                    row.update(pending_hides=merged)
                    enforce_pending_hides()
        except CannotApply, DatabaseError:
            continue  # The first waiting bundle is already shown in sync status.


def enforce_pending_hides() -> None:
    """Keep waiting hides provisional and record taken hides once their entries arrive."""
    taken: dict[str, bool] = {}
    applied = list(
        ReceivedBundle.objects.filter(applied_at__isnull=False).exclude(pending_hides={})
    )
    for row in applied:
        taken = merge_hides(taken, row.pending_hides)
    absent = apply_taken_hides(taken)
    for row in applied:
        remaining = {key: nsfw for key, nsfw in row.pending_hides.items() if key in absent}
        if remaining != row.pending_hides:
            row.pending_hides = remaining
            row.save(update_fields=["pending_hides"])
    for identifier, nsfw in selectors.waiting_hides(mode=PrivacyMode.PRIVATE).items():
        entity, record_id = parse_hide_key(identifier)
        stamp_pending_hide(record_id, nsfw=nsfw, entity=entity)


def _try_retry_held(*, now: datetime) -> None:
    try:
        retry_held(now=now)
    except DatabaseError:
        logger.warning("records held back not retried")


@sensitive_variables()
@transaction.atomic
def retry_held(*, now: datetime) -> None:
    """Retry exact revision matches, held links, clashes and own restored edits."""
    own = Machine.objects.values_list("name", flat=True).first()
    if not Conflict.objects.filter(closed_at__isnull=True).exists():
        return
    shapes = current_shapes()
    while _retry_pass(shapes=shapes, own=own, now=now):
        pass
    enforce_pending_hides()


@sensitive_variables()
def _retry_pass(*, shapes: Shapes, own: str | None, now: datetime) -> bool:
    with transaction.atomic():
        items = []
        for conflict in Conflict.objects.filter(closed_at__isnull=True).iterator():
            try:
                item = _check_held(conflict, shapes)
            except RefusedRecord:
                continue  # it was checked on arrival; a later app change: left waiting
            if conflict.machine != own and conflict.kind not in _CLOSED_WHEN_APPLIED:
                present, local = _here(item)
                if (
                    item.base != local
                    and local not in item.earlier
                    and not (item.operation == TOMBSTONE and not present)
                ):
                    continue
            _decide(item, machine=conflict.machine, sequence=conflict.sequence,
                    own=own, shapes=shapes)  # fmt: skip
            items.append((conflict, item))
        _apply_items([item for _, item in items], now=now)
        for conflict, item in items:
            _record_outcome(
                item, machine=conflict.machine, sequence=conflict.sequence, now=now, own=own,
                applied_as=ConflictClosed.APPLIED,
            )  # fmt: skip
        return any(
            item.outcome == _Outcome.APPLY
            or (item.outcome == _Outcome.SKIP and item.conflict is not None)
            for _, item in items
        )
