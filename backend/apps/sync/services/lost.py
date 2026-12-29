"""Track requests, declarations and send-backs for lost peer bundles."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from uuid import UUID

from django.db import models, transaction

from apps.sync.models import (
    ASKABLE,
    AppliedChange,
    GiveUp,
    Machine,
    OutgoingBundle,
    ReceivedBundle,
    SyncProblem,
)
from apps.vault import services as vault

logger = logging.getLogger("sync.lost")


class AskRefused(Exception):
    public_message = "Gói này không còn là gói đang chờ gửi lại. Xem lại trạng thái đồng bộ."


@transaction.atomic
def ask_resend(*, machine: str, sequence: int, now: datetime) -> None:
    own = Machine.objects.values_list("name", flat=True).first()
    problem = SyncProblem.objects.filter(machine=machine, sequence=sequence, kind__in=ASKABLE)
    if own is None or machine == own or sequence < 1 or not problem.exists():
        raise AskRefused(AskRefused.public_message)
    request, created = GiveUp.objects.get_or_create(
        machine=machine, before_sequence=None,
        defaults={"from_sequence": sequence, "asked_at": now},
    )  # fmt: skip
    if not created:
        request.from_sequence = min(request.from_sequence, sequence)
        request.asked_at, request.asked_in = now, None
        request.save(update_fields=["from_sequence", "asked_at", "asked_in"])


def last_received_sequence(machine: str) -> int:
    return (
        ReceivedBundle.objects.filter(machine=machine)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
        or 0
    )


def note_ask(number: int, *, now: datetime) -> None:
    """Remember an ask in the receipt transaction, even if its items will not apply."""
    own = Machine.objects.get()
    if number > max(own.sequence, last_received_sequence(own.name)):
        logger.warning("ignoring resend request for unwritten bundle %s", number)
        return
    declare_give_up(number, asked_at=now)


def _earliest_declared(machine: str, number: int) -> int:
    # A peer may have missed a declaration in the range we are about to replace.
    # Repeat its earliest loss so the peer can still send back that applied history.
    earlier = (
        GiveUp.objects.filter(machine=machine, declared_in__gte=number)
        .order_by("from_sequence")
        .values_list("from_sequence", flat=True)
        .first()
    )
    return number if earlier is None else min(number, earlier)


def declare_give_up(number: int, *, asked_at: datetime | None) -> None:
    own = Machine.objects.get().name
    number = _earliest_declared(own, number)
    pending, created = GiveUp.objects.get_or_create(
        machine=own, before_sequence=None,
        defaults={"from_sequence": number, "asked_at": asked_at},
    )  # fmt: skip
    if not created:
        pending.from_sequence = min(pending.from_sequence, number)
        pending.asked_at = pending.asked_at or asked_at
        pending.save(update_fields=["from_sequence", "asked_at"])


@transaction.atomic
def give_up_own(*, readable: Iterable[int], last: int, now: datetime) -> None:
    """Close the lost range before processing asks received during restore."""
    machine = Machine.objects.get().name
    numbers = sorted({*readable, last})
    for chunk in batched(numbers, 500, strict=False):
        ReceivedBundle.objects.bulk_create([
            ReceivedBundle(machine=machine, sequence=number, received_at=now, applied_at=now,
                           given_up_at=now)
            for number in chunk
        ])  # fmt: skip


def give_up_received(machine: str, *, first: int, before: int, now: datetime) -> None:
    """Close the range: what the sender still has of it comes with the replacement."""
    ReceivedBundle.objects.filter(
        machine=machine, sequence__gte=first, sequence__lt=before, applied_at__isnull=True
    ).update(given_up_at=now, applied_at=now)
    GiveUp.objects.filter(
        machine=machine, before_sequence__isnull=True, asked_at__isnull=False,
        from_sequence__gte=first,
    ).update(before_sequence=before)  # fmt: skip


def _applied_in(machine: str, *, first: int, before: int) -> models.QuerySet[AppliedChange]:
    return AppliedChange.objects.filter(machine=machine, sequence__gte=first, sequence__lt=before)


def note_send_back(machine: str, *, first: int, before: int) -> None:
    GiveUp.objects.create(machine=machine, from_sequence=first, before_sequence=before)


def record_applied_change(
    *, machine: str, sequence: int, entity: str, entity_id: UUID,
    revisions: Iterable[UUID | str | None],
) -> None:  # fmt: skip
    AppliedChange.objects.create(
        machine=machine, sequence=sequence, entity=entity, entity_id=entity_id,
        revs=sorted({str(rev) for rev in revisions if rev is not None}),
    )  # fmt: skip
    GiveUp.objects.filter(
        machine=machine, asked_at__isnull=True, from_sequence__lte=sequence,
        before_sequence__gt=sequence, resent_in__isnull=False,
    ).update(resent_in=None)  # fmt: skip


@dataclass(frozen=True)
class RecoveryPush:
    asks: list[GiveUp]
    gives_up: int | None
    send_backs: dict[UUID, int]  # range id -> applied rows in the push snapshot
    resend: set[tuple[str, UUID]]


def recovery_push(machine: str, *, declare_from: int | None = None) -> RecoveryPush:
    pending = GiveUp.objects.filter(before_sequence__isnull=True)
    gives_up = pending.filter(machine=machine).values_list("from_sequence", flat=True).first()
    if declare_from is not None:
        target = _earliest_declared(machine, declare_from)
        gives_up = target if gives_up is None else min(gives_up, target)
    asks_to_send = models.Q(asked_in__isnull=True)
    if gives_up is not None:
        asks_to_send |= models.Q(asked_in__gte=gives_up)
    asks = list(pending.exclude(machine=machine).filter(asks_to_send, asked_at__isnull=False))
    to_send = models.Q(resent_in__isnull=True)
    if gives_up is not None:
        to_send |= models.Q(resent_in__gte=gives_up)
    pending_replies = GiveUp.objects.exclude(machine=machine).filter(
        to_send, before_sequence__isnull=False, asked_at__isnull=True
    )
    send_backs: dict[UUID, int] = {}
    resend = set() if gives_up is None else vault.records_carried_since(gives_up)
    for row in pending_replies:
        if row.before_sequence is not None:
            applied = _applied_in(row.machine, first=row.from_sequence, before=row.before_sequence)
            records = list(applied.values_list("entity", "entity_id"))
            if records:
                send_backs[row.pk] = len(records)
                resend.update(records)
    return RecoveryPush(asks, gives_up, send_backs, resend)


def mark_declared(machine: str, *, first: int, bundle: int, at: datetime) -> None:
    vault.move_sent_changes(first=first, bundle=bundle, at=at)
    GiveUp.objects.filter(
        machine=machine, before_sequence__isnull=True, from_sequence__gte=first,
    ).update(declared_in=bundle, before_sequence=bundle)  # fmt: skip


def drop_superseded_outgoing(machine: str, *, first: int, before: int) -> None:
    """Drop any waiting own bundle covered by `first` and schedule a resend when needed."""
    OutgoingBundle.objects.filter(sequence__gte=first).delete()
    own_sequence = Machine.objects.values_list("sequence", flat=True).get()
    replayed_in_range = ReceivedBundle.objects.filter(
        machine=machine, sequence__gte=first, sequence__lt=before, given_up_at__isnull=True
    ).exists()
    if first <= own_sequence or replayed_in_range:
        declare_give_up(first, asked_at=None)


def mark_replayed_declared(machine: str, *, first: int, bundle: int, at: datetime) -> None:
    if not GiveUp.objects.filter(
        machine=machine, declared_in=bundle, before_sequence=bundle
    ).exists():
        GiveUp.objects.create(
            machine=machine, from_sequence=first, before_sequence=bundle, declared_in=bundle
        )
    drop_superseded_outgoing(machine, first=first, before=bundle)
    # An older own bundle may carry stale versions; never close our open give-up.
    if GiveUp.objects.filter(machine=machine, before_sequence__isnull=True).exists():
        return
    mark_declared(machine, first=first, bundle=bundle, at=at)


def mark_asked(asks: dict[str, int], *, bundle: int) -> None:
    """Record that replayed own bundle `bundle` already carried these open asks."""
    for target, first in asks.items():
        GiveUp.objects.filter(
            machine=target,
            before_sequence__isnull=True,
            asked_at__isnull=False,
            asked_in__isnull=True,
            from_sequence=first,
        ).update(asked_in=bundle)


def mark_pushed(machine: str, recovery: RecoveryPush, *, bundle: int, at: datetime) -> None:
    if recovery.gives_up is not None:
        mark_declared(machine, first=recovery.gives_up, bundle=bundle, at=at)
    for ask in recovery.asks:
        # The owner can ask again while the bundle is being sealed.
        GiveUp.objects.filter(
            pk=ask.pk, asked_in=ask.asked_in, before_sequence__isnull=True,
            asked_at=ask.asked_at, from_sequence=ask.from_sequence,
        ).update(asked_in=bundle)  # fmt: skip
    for row in GiveUp.objects.filter(pk__in=recovery.send_backs):
        if row.before_sequence is not None:
            applied = _applied_in(row.machine, first=row.from_sequence, before=row.before_sequence)
            # A conflict can apply after the push snapshot, while the bundle is sealed.
            row.resent_in = bundle if applied.count() == recovery.send_backs[row.pk] else None
            row.save(update_fields=["resent_in"])
