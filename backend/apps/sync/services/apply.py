"""Apply received bundles (docs/modules/sync.md → Slice 4).

Each machine's received bundles are applied in sequence order, one bundle in one
transaction that also marks it applied: a bundle applies whole or not at all, and never
twice. Each item follows the rule table (docs/sync-backup.md → Pull and apply): applied
when it is based on what this machine has, skipped when this machine already has it, and
otherwise kept as a conflict with this machine's version untouched. Nothing here writes
an outbox change (the other machine already has what it sent), but one: when the other
machine brings back a record it had deleted, what its delete removed by the cascade alone
is sent again from here (slice 5).

The bundles hold every record, PRIVATE ones too: the functions that hold them hide
their locals from Django's error reports (honoured when DEBUG is off, as in real use).
Logs carry machine names, numbers and ids only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import ProtectedError, Q, QuerySet, RestrictedError
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, bundle
from apps.sync.models import (
    Conflict,
    ConflictClosed,
    ConflictKind,
    Machine,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
    Tombstone,
)
from apps.vault import services as vault
from apps.vault.replica import (
    Prepared,
    RefusedRecord,
    Shapes,
    current_shapes,
    delete_received,
    dependents,
    hide_as_there,
    hide_entry,
    link_exists,
    local_rev,
    prepare_received,
    record_model,
    restamp,
    write_received,
)
from shared.ids import new_id

logger = logging.getLogger("sync.apply")

UPSERT, TOMBSTONE = "upsert", "tombstone"


class CannotApply(Exception):
    """This bundle cannot be applied: its file is gone or it holds what this app refuses."""


class _ReplayWaiting(Exception):
    """Applying the bundle now would replace a held change from our own history."""


class _Outcome(StrEnum):
    APPLY = "apply"
    SKIP = "skip"
    CONFLICT = "conflict"


@dataclass
class _Item:
    """One incoming change, checked: what it is, its rows, and what to do with it."""

    raw: dict[str, Any]  # as it arrived (the JSON kept in a conflict)
    entity: str
    entity_id: UUID
    base: UUID | None
    rev: UUID
    operation: str
    prepared: Prepared | None  # None for a tombstone
    outcome: _Outcome = _Outcome.SKIP
    kind: ConflictKind | None = None
    local_rev: UUID | None = None
    conflict: Conflict | None = None  # the open conflict on its record, if any


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise RefusedRecord
    try:
        return UUID(value)
    except ValueError:
        raise RefusedRecord from None


@sensitive_variables()
def _check(raw: object, shapes: Shapes) -> _Item:
    """An item of a bundle, checked against this app, or RefusedRecord."""
    if not isinstance(raw, dict) or set(raw) != {
        "entity", "id", "base_rev", "rev", "operation", "record"
    }:  # fmt: skip
        raise RefusedRecord
    entity, operation = raw["entity"], raw["operation"]
    if not isinstance(entity, str) or operation not in (UPSERT, TOMBSTONE):
        raise RefusedRecord
    record_model(entity)  # a record type this app syncs
    entity_id, rev = _uuid(raw["id"]), _uuid(raw["rev"])
    base = None if raw["base_rev"] is None else _uuid(raw["base_rev"])
    if operation == TOMBSTONE:
        if raw["record"] is not None:
            raise RefusedRecord
        prepared = None
    else:
        prepared = prepare_received(entity, entity_id, rev, raw["record"], shapes)
    return _Item(raw, entity, entity_id, base, rev, operation, prepared)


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
def _decide(item: _Item) -> None:
    """The rule table, for one item."""
    item.conflict = Conflict.objects.filter(
        entity=item.entity, entity_id=item.entity_id, closed_at__isnull=True
    ).first()
    if item.conflict is not None and str(item.base) == item.conflict.incoming_item()["rev"]:
        # A later change to a record already waiting: it continues the waiting one, so
        # it is judged from where that one started (as several changes travel as one).
        stored = item.conflict.incoming_item()["base_rev"]
        item.base = None if stored is None else UUID(stored)
        item.raw = dict(item.raw, base_rev=stored)
    present, here = _here(item)
    item.local_rev = here
    if item.rev == here:
        item.outcome = _Outcome.SKIP
    elif item.operation == UPSERT and item.base == here:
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
    elif not present:
        item.outcome = _Outcome.SKIP  # deleted on both machines, or never here
    elif item.base == here:
        item.outcome = _Outcome.APPLY
    else:
        item.outcome, item.kind = _Outcome.CONFLICT, ConflictKind.DELETED_THERE


def _hold(item: _Item, kind: ConflictKind) -> None:
    item.outcome, item.kind = _Outcome.CONFLICT, kind


def _decide_replay(item: _Item) -> None:
    _decide(item)
    if (
        item.operation == TOMBSTONE and item.outcome == _Outcome.SKIP
        and item.base is not None and item.local_rev is None
    ):  # fmt: skip
        # The peer can still be about to recreate the base of this own deletion.
        _hold(item, ConflictKind.NEVER_HERE)


def _hold_missing_links(items: list[_Item]) -> None:
    """Hold back every item that points at a record this machine will not have after
    the bundle (not here and not written by it, or deleted by it), until none is left."""
    changed = True
    while changed:
        changed = False
        applying = [i for i in items if i.outcome == _Outcome.APPLY]
        written = {(i.entity, i.entity_id) for i in applying if i.operation == UPSERT}
        deleted = {(i.entity, i.entity_id) for i in applying if i.operation == TOMBSTONE}
        for item in applying:
            if item.prepared is None:
                continue
            for link in item.prepared.links:
                key = (link.entity, link.pk)
                if key in written or (key not in deleted and link_exists(link)):
                    continue
                _hold(item, ConflictKind.MISSING_LINK)
                changed = True
                break


# A record held back only until something here changes is retried after every apply;
# once it applies, its conflict closes this way.
_CLOSED_WHEN_APPLIED = {
    ConflictKind.MISSING_LINK: ConflictClosed.APPLIED,
    ConflictKind.CLASH: ConflictClosed.APPLIED_AFTER_CLASH,
}


class _Clash(Exception):
    def __init__(self, item: _Item) -> None:
        self.item = item


@sensitive_variables()
def _write_all(items: list[_Item], *, now: datetime) -> None:
    """Write the items to apply; the first one that breaks a rule enforced here (a
    unique name, a protected link) raises _Clash after undoing its own savepoint."""
    for item in items:
        if item.outcome != _Outcome.APPLY:
            continue
        try:
            with transaction.atomic():
                if item.prepared is None:
                    delete_received(item.entity, item.entity_id)
                    Tombstone.objects.update_or_create(
                        entity=item.entity, entity_id=item.entity_id,
                        defaults={"rev": item.rev, "deleted_at": now},
                    )  # fmt: skip
                else:
                    write_received(item.prepared)
                    Tombstone.objects.filter(entity=item.entity, entity_id=item.entity_id).delete()
        except IntegrityError, ProtectedError, RestrictedError:
            raise _Clash(item) from None


@sensitive_variables()
def _apply_items(items: list[_Item], *, now: datetime) -> None:
    """Write what applies; a clash is held back and the rest written again, so no item
    is left half-applied or pointing at a held one."""
    order, deferred = list(items), set()
    while True:
        _hold_missing_links(order)
        try:
            with transaction.atomic():
                _write_all(order, now=now)
            return
        except _Clash as clash:
            if id(clash.item) in deferred:
                _hold(clash.item, ConflictKind.CLASH)
            else:
                # Items come in the order of each record's first change, not of what
                # depends on what (a rename that frees a name, a move off a platform
                # being deleted): try it once more after every other item.
                deferred.add(id(clash.item))
                order.remove(clash.item)
                order.append(clash.item)


@sensitive_variables()
def _record_outcome(
    item: _Item, *, machine: str, sequence: int, now: datetime,
    applied_as: ConflictClosed = ConflictClosed.RESOLVED_THERE,
) -> None:  # fmt: skip
    if item.outcome == _Outcome.CONFLICT and item.kind is not None:
        fields = {"kind": item.kind, "machine": machine, "sequence": sequence,
                  "local_rev": item.local_rev, "incoming": json.dumps(item.raw),
                  "detected_at": now}  # fmt: skip
        if item.conflict is None:
            Conflict.objects.create(entity=item.entity, entity_id=item.entity_id, **fields)
        else:
            Conflict.objects.filter(pk=item.conflict.pk).update(**fields)
        if item.prepared is not None:
            hide_as_there(item.prepared)  # a hide never waits for the owner
        return
    if item.operation == TOMBSTONE and item.outcome == _Outcome.SKIP and item.local_rev:
        # Deleted on both machines: remember theirs too, so a restore based on it applies.
        Tombstone.objects.update_or_create(
            entity=item.entity, entity_id=item.entity_id,
            defaults={"rev": item.rev, "deleted_at": now},
        )  # fmt: skip
    if item.conflict is not None:  # applied or already here: nothing waits any more
        kind = ConflictKind(item.conflict.kind)
        how = ConflictClosed.RESOLVED_THERE
        if item.outcome == _Outcome.APPLY and str(item.rev) == item.conflict.incoming_item()["rev"]:
            how = _CLOSED_WHEN_APPLIED.get(kind, applied_as)  # the held version itself
        Conflict.objects.filter(pk=item.conflict.pk).update(closed_at=now, closed_how=how)
        if (
            kind == ConflictKind.DELETED_THERE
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
def _apply_bundle(
    received: ReceivedBundle, *, folder: adapters.SyncFolder, secret: str, now: datetime,
    own: str | None,
) -> bool:  # fmt: skip
    """Apply one bundle; False when another run applied it first."""
    with transaction.atomic():
        # Checked again inside the transaction (it holds the write lock): two syncs at
        # once never apply a bundle twice.
        if ReceivedBundle.objects.filter(pk=received.pk, applied_at__isnull=False).exists():
            return False
        name = bundle.bundle_file_name(received.machine, received.sequence)
        try:
            opened = bundle.read_bundle(folder.read(name), secret=secret)
        except OSError, bundle.BundleError:
            raise CannotApply from None
        if (opened.machine, opened.sequence) != (received.machine, received.sequence):
            raise CannotApply
        shapes = current_shapes()
        try:
            items = [_check(raw, shapes) for raw in opened.changes]
        except RefusedRecord:
            raise CannotApply from None
        _apply_with_replay(items, machine=received.machine, own=own, now=now, shapes=shapes)
        for item in items:
            _record_outcome(item, machine=received.machine, sequence=received.sequence, now=now)
        ReceivedBundle.objects.filter(pk=received.pk).update(applied_at=now)
    return True


@sensitive_variables()
def _apply_with_replay(
    items: list[_Item], *, machine: str, own: str | None, now: datetime, shapes: Shapes
) -> None:
    protected = []
    decide = _decide_replay if machine == own else _decide
    for item in items:
        original_base = item.base
        decide(item)
        held = item.conflict
        if held is None or held.machine != own:
            continue
        held_rev = held.incoming_item()["rev"]
        continues = str(original_base) == held_rev
        if continues and machine == own:
            continue  # a chain of own changes can still be held as one
        protected.append((item, held, continues or str(item.rev) == held_rev))
    _apply_items(items, now=now)
    for item, held, advances in protected:
        if item.outcome == _Outcome.CONFLICT:
            # The open conflict slot is needed for the earlier revision. Leave this
            # bundle waiting in the folder and revisit it once that revision applies.
            raise _ReplayWaiting
        if not advances:
            item.conflict = None  # an earlier revision arrived; the future one is still held
            if item.outcome == _Outcome.APPLY:
                _keep_replay_hidden(held, shapes=shapes)


@sensitive_variables()
def _keep_replay_hidden(held: Conflict, *, shapes: Shapes) -> None:
    # The base may be PUBLIC while the held newer revision is PRIVATE. A reader can
    # run as soon as this transaction commits, before the held revision is retried.
    try:
        item = _check(held.incoming_item(), shapes)
    except RefusedRecord:
        hide_entry(held.entity, held.entity_id)
    else:
        if item.prepared is not None:
            hide_as_there(item.prepared)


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
    """Apply every received bundle not applied yet, each machine's in order; how many.
    Then try again the records held back for a missing link or a clash."""
    secret = adapters.keys.get()
    folder = adapters.sync_folder()
    if secret is None or folder is None:
        return 0
    own = Machine.objects.values_list("name", flat=True).first()
    applied = 0
    while True:
        count, replay_waiting = _apply_waiting(folder=folder, secret=secret, own=own, now=now)
        applied += count
        if not replay_waiting or count == 0:
            break
    try:
        retry_held(now=now)
    except DatabaseError:  # tried again at the next run; the bundles above are applied
        logger.warning("records held back not retried")
    return applied


@sensitive_variables()
def _apply_waiting(
    *, folder: adapters.SyncFolder, secret: str, own: str | None, now: datetime
) -> tuple[int, bool]:
    applied = 0
    replay_waiting = False
    for machine, waiting in _waiting_by_machine(own):
        for received in waiting:
            try:
                done = _apply_bundle(received, folder=folder, secret=secret, now=now, own=own)
            except _ReplayWaiting:
                replay_waiting = True
                break
            except CannotApply, DatabaseError:
                logger.warning("bundle %s-%s not applied", machine, received.sequence)
                SyncProblem.objects.update_or_create(
                    machine=machine,
                    defaults={"kind": ProblemKind.CANNOT_APPLY, "sequence": received.sequence,
                              "seen_at": now},
                )  # fmt: skip
                break
            applied += done
            if done and machine != own and own is not None:
                # A following peer bundle can already depend on this held own rev.
                _retry_replay(own, now=now)
        else:
            SyncProblem.objects.filter(machine=machine, kind=ProblemKind.CANNOT_APPLY).delete()
    return applied, replay_waiting


def _retry_replay(own: str, *, now: datetime) -> None:
    try:
        _retry(Conflict.objects.filter(machine=own, closed_at__isnull=True), own=own, now=now)
    except DatabaseError:
        logger.warning("own records held back not retried")


@sensitive_variables()
def retry_held(*, now: datetime) -> None:
    """Retry held links, clashes and own restored edits once their prerequisites arrive."""
    own = Machine.objects.values_list("name", flat=True).first()
    held = Conflict.objects.filter(
        Q(kind__in=list(_CLOSED_WHEN_APPLIED)) | Q(machine=own), closed_at__isnull=True
    )
    _retry(held, own=own, now=now)


@sensitive_variables()
def _retry(held: QuerySet[Conflict], *, own: str | None, now: datetime) -> None:
    if not held.exists():
        return
    shapes = current_shapes()
    while _retry_pass(held, shapes=shapes, own=own, now=now):
        pass


@sensitive_variables()
def _retry_pass(
    held: QuerySet[Conflict], *, shapes: Shapes, own: str | None, now: datetime
) -> bool:
    with transaction.atomic():
        items = []
        for conflict in held.iterator():
            try:
                item = _check(conflict.incoming_item(), shapes)
            except RefusedRecord:
                continue  # it was checked on arrival; a later app change: left waiting
            decide = _decide_replay if conflict.machine == own else _decide
            decide(item)
            items.append((conflict, item))
        _apply_items([item for _, item in items], now=now)
        for conflict, item in items:
            _record_outcome(
                item, machine=conflict.machine, sequence=conflict.sequence, now=now,
                applied_as=ConflictClosed.APPLIED,
            )  # fmt: skip
        return any(item.outcome == _Outcome.APPLY for _, item in items)
