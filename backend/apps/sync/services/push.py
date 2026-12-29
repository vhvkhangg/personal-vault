"""Push through the OutgoingBundle transactional outbox, and full sync orchestration
(docs/modules/sync.md → Slices 3 and 6).

Pattern: transactional outbox (`OutgoingBundle`). A push commits its bookkeeping and
sealed bundle bytes in one transaction, backs up the live database (so the backup holds
the waiting bundle too), writes those exact bytes to PV-Sync, and then deletes the
waiting row. A retry always delivers the exact same bytes for bundle N; new edits go in
N+1.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import bundle, records
from apps.sync.models import Machine, OutgoingBundle, ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.services import backup, transfer
from apps.sync.services.apply import apply_received
from apps.sync.services.lock import SyncBusy, sync_lock
from apps.sync.services.lost import (
    declare_give_up,
    last_received_sequence,
    mark_pushed,
    recovery_push,
)
from apps.sync.services.secrets import KeysNotFound, KeyStoreUnreadable
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class SyncResult:
    sent: int | None  # the last bundle number delivered in this run, None when none
    received: int
    applied: int = 0  # received bundles applied (slice 4)


class _Delivery(StrEnum):
    WRITTEN = "written"
    ALREADY_THERE = "already_there"
    HEALED = "healed"


# Problems with this machine itself, whatever name it had when they were recorded.
_OWN_PROBLEMS = {
    transfer.SameMachineName: ProblemKind.SAME_NAME,
    transfer.PassphraseChanged: ProblemKind.OWN_PASSPHRASE,
    KeysNotFound: ProblemKind.OWN_PASSPHRASE,
    KeyStoreUnreadable: ProblemKind.OWN_PASSPHRASE,
    transfer.SyncFolderFailed: ProblemKind.FOLDER,
}


def _fresh_state(
    *, sequence: int, fresh_from: int, last_received: int, highest_in_folder: int = 0
) -> tuple[int, bool]:
    known = max(sequence, highest_in_folder, last_received)
    return known, fresh_from > known


def deleted_ids(entity: str, ids: Iterable[UUID], *, now: datetime) -> set[UUID]:
    """Which of `ids` of `entity` have a final delete: received, or own whose bundle reached
    `PV-Sync` 30 days ago or more with no newer own delete waiting, no open conflict, no sync
    problem and no unapplied bundle. For background work: its answer never reaches a page or
    an API answer."""
    return records.deleted_ids(entity, ids, now=now)


def has_to_send() -> bool:
    """Whether the next sync has something to push, reading the database only."""
    machine = Machine.objects.first()
    if machine is None:
        return False
    if vault_selectors.list_changes(mode=PrivacyMode.PRIVATE).filter(sent_at__isnull=True).exists():
        return True
    _, fresh = _fresh_state(
        sequence=machine.sequence,
        fresh_from=machine.fresh_from,
        last_received=last_received_sequence(machine.name),
    )
    if fresh:
        return True
    recovery = recovery_push(machine.name)
    if recovery.asks or recovery.gives_up is not None or recovery.send_backs:
        return True
    # Checked last: a push that commits meanwhile moves work from changes/recovery here.
    return OutgoingBundle.objects.exists()


def _heal_damaged_outgoing(sequence: int) -> None:
    with transaction.atomic():
        OutgoingBundle.objects.filter(pk=sequence).delete()
        declare_give_up(sequence, asked_at=None)


@sensitive_variables()
def _refresh_session(session: transfer.Session) -> transfer.Session:
    with transfer.folder_errors():
        names = session.folder.names()
    return replace(
        session,
        machine=Machine.objects.get(pk=session.machine.pk),
        names=names,
    )


def _finish_delivery(sequence: int, *, now: datetime) -> None:
    with transaction.atomic():
        vault.mark_bundle_delivered(sequence, at=now)
        OutgoingBundle.objects.filter(pk=sequence).delete()


@sensitive_variables()
def _resolve_existing_file(
    session: transfer.Session, waiting: OutgoingBundle, data: bytes, *, now: datetime
) -> _Delivery | None:
    state = transfer.inspect_outgoing_file(
        session.folder,
        machine=session.machine.name,
        sequence=waiting.sequence,
        data=data,
        secret=session.keys.ring,
    )
    if state is transfer.OutgoingFileState.ABSENT:
        return None
    if state is transfer.OutgoingFileState.SAME:
        _finish_delivery(waiting.sequence, now=now)
        return _Delivery.ALREADY_THERE
    if state is transfer.OutgoingFileState.ANOTHER_BUNDLE:
        raise transfer.SameMachineName
    _heal_damaged_outgoing(waiting.sequence)
    return _Delivery.HEALED


@sensitive_variables()
def _deliver(session: transfer.Session, waiting: OutgoingBundle, *, now: datetime) -> _Delivery:
    """Back up the post-push state, write the waiting bundle's bytes to PV-Sync, and drop
    the waiting row. Identical bytes already on disk simply clear the row; a damaged file
    is healed by declaring give-up; another bundle of ours at the same number raises
    SameMachineName."""
    name = bundle.bundle_file_name(session.machine.name, waiting.sequence)
    data = bytes(waiting.data)
    existing = _resolve_existing_file(session, waiting, data, now=now)
    if existing is not None:
        return existing
    # A failed backup never stops delivery; backup_for_push already kept its problem.
    with suppress(backup.BackupError):
        backup.backup_for_push(session.machine, now=now)
    with transfer.folder_errors():
        try:
            session.folder.write_new(name, data)
        except FileExistsError:
            race = _resolve_existing_file(session, waiting, data, now=now)
            if race is None:
                raise transfer.SyncFolderFailed from None
            return race
    _finish_delivery(waiting.sequence, now=now)
    return _Delivery.WRITTEN


@sensitive_variables()
def _deliver_waiting(
    session: transfer.Session, *, now: datetime
) -> tuple[transfer.Session, int | None]:
    waiting = OutgoingBundle.objects.order_by("sequence").first()
    if waiting is None:
        return session, None
    outcome = _deliver(session, waiting, now=now)
    delivered = waiting.sequence if outcome is _Delivery.WRITTEN else None
    return _refresh_session(session), delivered


@sensitive_variables()
def _push(session: transfer.Session, *, now: datetime) -> int | None:
    machine = session.machine
    with transaction.atomic():
        expected_sequence, fresh_from = Machine.objects.values_list("sequence", "fresh_from").get(
            pk=machine.pk
        )
        last_received = last_received_sequence(machine.name)
        highest_in_folder = transfer.highest_own(session)
        own_latest = max(expected_sequence, last_received)
        if highest_in_folder < own_latest and not session.had_identity:
            return None
        known, fresh = _fresh_state(
            sequence=expected_sequence,
            fresh_from=fresh_from,
            last_received=last_received,
            highest_in_folder=highest_in_folder,
        )
        if highest_in_folder < own_latest:
            declare_from: int | None = highest_in_folder + 1
        elif fresh:
            declare_from = known + 1
        else:
            declare_from = None
        recovery = recovery_push(machine.name, declare_from=declare_from)
        change_ids, items = records.unsent_items(resend=recovery.resend)
    if not items and not recovery.asks and recovery.gives_up is None and not recovery.send_backs:
        vault.mark_sent(change_ids, at=now, bundle=None)
        return None
    if session.keys.sealing is None:
        raise transfer.SyncFolderFailed
    # Past every file of ours too: a bundle written before a crash is never replaced.
    sequence = (fresh_from if fresh else known) + 1
    # Outside any transaction: sealing a large bundle does not hold SQLite's write lock.
    data = bundle.make_bundle(
        items,
        machine=machine.name,
        sequence=sequence,
        now=now,
        secret=session.keys.sealing,
        gives_up=recovery.gives_up,
        asks={ask.machine: ask.from_sequence for ask in recovery.asks},
    )
    # Pattern: transactional outbox. Commit push bookkeeping and the sealed bundle together;
    # another process may have pushed while this one sealed (`sync_lock` is per-process).
    with transaction.atomic():
        if (
            OutgoingBundle.objects.exists()
            or Machine.objects.values_list("sequence", flat=True).get(pk=machine.pk)
            != expected_sequence
            or last_received_sequence(machine.name) != last_received
        ):
            raise SyncBusy
        if declare_from is not None:
            declare_give_up(declare_from, asked_at=None)
        vault.mark_sent(change_ids, at=now, bundle=sequence if items else None)
        mark_pushed(machine.name, recovery, bundle=sequence, at=now)
        Machine.objects.filter(pk=machine.pk).update(sequence=sequence, last_push_at=now)
        waiting = OutgoingBundle.objects.create(sequence=sequence, data=data, created_at=now)
    outcome = _deliver(session, waiting, now=now)
    return sequence if outcome is _Delivery.WRITTEN else None


@sensitive_variables()
def push(*, now: datetime) -> int | None:
    """Deliver any waiting bundle, then seal and deliver waiting changes."""
    session = transfer.open_session(now=now)
    session, delivered = _deliver_waiting(session, now=now)
    sent = _push(session, now=now)
    return sent if sent is not None else delivered


@sensitive_variables()
def sync_now(*, now: datetime) -> SyncResult:
    """Deliver any waiting bundle, receive own history, then push, pull and apply."""
    with sync_lock():
        return _sync_now(now=now)


@sensitive_variables()
def _sync_now(*, now: datetime) -> SyncResult:
    machine = Machine.objects.first()
    try:
        session = transfer.open_session(now=now)
        session, delivered = _deliver_waiting(session, now=now)
        own, complete = transfer.receive_own_newer(session, now=now)
        pending_own = ReceivedBundle.objects.filter(
            machine=session.machine.name, applied_at__isnull=True
        )
        if pending_own.exists():
            other_received, pre_applied = transfer.pull_others(session, now=now)
            received = own + other_received
            applied = pre_applied + apply_received(now=now)
            sent = _push(session, now=now) if complete and not pending_own.exists() else None
        else:
            sent = _push(session, now=now) if complete else None
            other_received, pre_applied = transfer.pull_others(session, now=now)
            received = own + other_received
            applied = pre_applied + apply_received(now=now)
        result = SyncResult(
            sent=sent if sent is not None else delivered,
            received=received,
            applied=applied,
        )
    except transfer.SyncError as error:
        problem = _OWN_PROBLEMS.get(type(error))
        if machine is not None and problem is not None:
            transfer.set_problem(machine.name, problem, sequence=None, now=now)
        raise
    SyncProblem.objects.filter(kind__in=[*_OWN_PROBLEMS.values(), ProblemKind.UNEXPECTED]).delete()
    return result
