"""Push and pull through the sync folder (docs/modules/sync.md → Slice 3).

Push: this machine's waiting changes become one sealed bundle in the folder. Pull: the
other machine's bundles are opened, checked and recorded as received, in order (slice 4
applies them). Push and pull are the only code that may use `sync.records` and
`sync.bundle` (import-linter allow-lists): they hold every record, PRIVATE ones too, so
the functions that hold the secret or records hide their locals from Django's error
reports (which honour that only when DEBUG is off, as in real use).

They run in PRIVATE mode only: from the admin (a PRIVATE-mode tool) or the owner's
command. Errors are fixed texts, never a record value or the passphrase.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, bundle, records
from apps.sync.models import Machine, ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.services.apply import apply_received, enforce_pending_hides, verified_hides
from apps.sync.services.lost import (
    finish_own_give_up,
    give_up_own,
    give_up_received,
    last_received_sequence,
    mark_declared,
    mark_pushed,
    note_ask,
    recovery_push,
)
from apps.vault import services as vault


class SyncError(Exception):
    public_message = "Đồng bộ chưa xong."


class NotSetUp(SyncError):
    public_message = "Máy này chưa thiết lập đồng bộ: chạy manage.py sync_setup."


class NoSyncFolder(SyncError):
    public_message = "Chưa đặt thư mục đồng bộ: thêm PV_SYNC_DIR vào file .env."


class SameMachineName(SyncError):
    public_message = "Một máy khác cũng dùng tên máy này: đặt tên khác bằng sync_setup."


class PassphraseChanged(SyncError):
    public_message = (
        "File nhận diện của máy này không mở được bằng passphrase hiện tại: nhập lại"
        " passphrase cũ bằng sync_setup --passphrase-only."
    )


class OtherMachinePassphrase(SyncError):
    public_message = (
        "Chưa mở được file nhận diện của máy kia. Google Drive đang tải thì đợi một lát rồi "
        "thử lại; nếu không phải vậy thì nhập lại đúng passphrase bằng "
        "sync_setup --passphrase-only."
    )


class IdentityCheckStatus(StrEnum):
    NO_FOLDER = "no_folder"
    NO_FILES = "no_files"
    OK = "ok"
    CANNOT_OPEN = "cannot_open"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class IdentityCheck:
    status: IdentityCheckStatus
    machine: str | None = None


class SyncBusy(SyncError):
    public_message = "Đang đồng bộ; thử lại sau ít giây."


class SyncFolderFailed(SyncError):
    public_message = "Không đọc hoặc ghi được thư mục đồng bộ."


@dataclass(frozen=True)
class SyncResult:
    sent: int | None  # the bundle number written, None when nothing waited
    received: int
    applied: int = 0  # received bundles applied (slice 4)


@dataclass(frozen=True)
class CatchUp:
    lost: tuple[str, ...] = ()
    waiting: tuple[str, ...] = ()
    given_up: range = range(0)


@dataclass(frozen=True)
class _Session:
    machine: Machine
    secret: str = field(repr=False)
    folder: adapters.SyncFolder
    names: list[str]


@contextmanager
def _folder_errors() -> Iterator[None]:
    try:
        yield
    except OSError:
        raise SyncFolderFailed from None


@sensitive_variables()
def _open_session(*, now: datetime) -> _Session:
    """This machine, set up, with its name claimed in the folder."""
    machine = Machine.objects.first()
    secret = adapters.keys.get()
    if machine is None or secret is None:
        raise NotSetUp
    folder = adapters.sync_folder()
    if folder is None:
        raise NoSyncFolder
    with _folder_errors():
        session = _Session(machine=machine, secret=secret, folder=folder, names=folder.names())
        _claim_name(session, now=now)
    return session


@sensitive_variables("secret", "data")
def check_folder_passphrase(
    secret: str,
    *,
    folder: adapters.SyncFolder | None = None,
    names: Iterable[str] | None = None,
    exclude: str | None = None,
) -> IdentityCheck:
    """Check whether `secret` opens every identity file in the sync folder."""
    if folder is None:
        folder = adapters.sync_folder()
    if folder is None:
        return IdentityCheck(IdentityCheckStatus.NO_FOLDER)
    if names is None:
        try:
            names = folder.names()
        except OSError:
            return IdentityCheck(IdentityCheckStatus.UNREADABLE)
    identities = sorted(
        (machine, name)
        for name in names
        if (machine := bundle.parse_machine_file_name(name)) is not None and machine != exclude
    )
    if not identities:
        return IdentityCheck(IdentityCheckStatus.NO_FILES)
    for machine, name in identities:
        try:
            data = folder.read(name)
        except OSError:
            return IdentityCheck(IdentityCheckStatus.UNREADABLE, machine=machine)
        try:
            found_machine, _ = bundle.read_machine_file(data, secret=secret)
        except bundle.BundleError:
            return IdentityCheck(IdentityCheckStatus.CANNOT_OPEN, machine=machine)
        if found_machine != machine:
            return IdentityCheck(IdentityCheckStatus.CANNOT_OPEN, machine=machine)
    return IdentityCheck(IdentityCheckStatus.OK)


@sensitive_variables()
def _check_peer_identities(
    secret: str, *, folder: adapters.SyncFolder, names: list[str], own: str, now: datetime
) -> None:
    check = check_folder_passphrase(secret, folder=folder, names=names, exclude=own)
    if check.status in (IdentityCheckStatus.CANNOT_OPEN, IdentityCheckStatus.UNREADABLE):
        if check.machine is None:
            raise SyncFolderFailed
        _set_problem(check.machine, ProblemKind.OTHER_PASSPHRASE, sequence=None, now=now)
        raise OtherMachinePassphrase


@sensitive_variables()
def check_sealing_passphrase(machine: Machine, *, secret: str) -> None:
    """Verify this machine's own identity file (when present) or peer files before sealing."""
    folder = adapters.sync_folder()
    if folder is None:
        return
    with _folder_errors():
        names = folder.names()
        if bundle.machine_file_name(machine.name) in names:
            _check_machine_claim(folder, machine.name, machine.machine_id, secret=secret)
            return
        _check_peer_identities(
            secret, folder=folder, names=names, own=machine.name, now=vault.clock.now()
        )


@sensitive_variables()
def _claim_name(session: _Session, *, now: datetime) -> None:
    """Leave this machine's sealed id in the folder, or check the one there is ours: the
    same name with another id is a second machine; a file that no longer opens was sealed
    with this machine's earlier passphrase (or, rarely, by a same-named machine)."""
    machine = session.machine
    name = bundle.machine_file_name(machine.name)
    if name not in session.names:
        _check_peer_identities(
            session.secret, folder=session.folder, names=session.names, own=machine.name, now=now
        )
        data = bundle.make_machine_file(
            machine=machine.name, machine_id=machine.machine_id, secret=session.secret
        )
        session.folder.write_new(name, data)
        return
    _check_machine_claim(session.folder, machine.name, machine.machine_id, secret=session.secret)


@sensitive_variables()
def _check_machine_claim(
    folder: adapters.SyncFolder, machine: str, machine_id: UUID, *, secret: str
) -> None:
    try:
        found = bundle.read_machine_file(
            folder.read(bundle.machine_file_name(machine)), secret=secret
        )
    except bundle.UnreadableBundle:
        # Our own file, sealed with the passphrase this machine used before.
        raise PassphraseChanged from None
    except bundle.BundleError:
        raise SameMachineName from None
    if found != (machine, machine_id):
        raise SameMachineName


@sensitive_variables()
def claim_backup_owner(machine: Machine, *, secret: str, now: datetime) -> None:
    folder = adapters.sync_folder()
    if folder is None:
        raise NoSyncFolder
    with _folder_errors():
        _claim_name(
            _Session(machine=machine, secret=secret, folder=folder, names=folder.names()), now=now
        )


@sensitive_variables()
def check_restored_owner(machine: str, machine_id: UUID, *, secret: str) -> bool:
    folder = adapters.sync_folder()
    if folder is None:
        raise NoSyncFolder
    with _folder_errors():
        if bundle.machine_file_name(machine) not in folder.names():
            return False
        _check_machine_claim(folder, machine, machine_id, secret=secret)
    return True


def _highest_own(session: _Session) -> int:
    return max(_own_files(session), default=0)


@sensitive_variables()
def _push(session: _Session, *, now: datetime) -> int | None:
    machine = session.machine
    with transaction.atomic():
        recovery = recovery_push(machine.name)
        change_ids, items = records.unsent_items(resend=recovery.resend)
    if not items and not recovery.asks and recovery.gives_up is None and not recovery.send_backs:
        vault.mark_sent(change_ids, at=now, bundle=None)
        return None
    # Past every file of ours too: a bundle written before a crash is never replaced.
    sequence = (
        max(machine.sequence, _highest_own(session), last_received_sequence(machine.name)) + 1
    )
    # The timer supplies the start time, which can predate an edit in this snapshot.
    latest_ms = max(
        (change_id.time for change_id in change_ids if change_id.version == 7), default=0
    )
    written = max(now, datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=latest_ms))
    data = bundle.make_bundle(
        items, machine=machine.name, sequence=sequence, now=written, secret=session.secret,
        gives_up=recovery.gives_up, asks={ask.machine: ask.from_sequence for ask in recovery.asks},
    )  # fmt: skip
    with _folder_errors():
        session.folder.write_new(bundle.bundle_file_name(machine.name, sequence), data)
    # Pattern: Unit of Work. Only once the file is in place; a crash before this line
    # leaves the changes waiting, and the next push sends them again.
    with transaction.atomic():
        vault.mark_sent(change_ids, at=now, bundle=sequence if items else None)
        mark_pushed(machine.name, recovery, bundle=sequence)
        Machine.objects.filter(pk=machine.pk).update(sequence=sequence, last_push_at=now)
    return sequence


def _set_problem(machine: str, kind: ProblemKind, *, sequence: int | None, now: datetime) -> None:
    SyncProblem.objects.update_or_create(
        machine=machine, defaults={"kind": kind, "sequence": sequence, "seen_at": now}
    )


# Problems with this machine itself, whatever name it had when they were recorded.
_OWN_PROBLEMS = {
    SameMachineName: ProblemKind.SAME_NAME,
    PassphraseChanged: ProblemKind.OWN_PASSPHRASE,
    SyncFolderFailed: ProblemKind.FOLDER,
}


_PROBLEM_OF = {
    bundle.UnreadableBundle: ProblemKind.UNREADABLE,
    bundle.UnknownBundleFormat: ProblemKind.UNKNOWN_FORMAT,
    bundle.NewerSchema: ProblemKind.NEWER_APP,
}


def _other_machines(session: _Session) -> dict[str, dict[int, str]]:
    """Each other machine seen in the folder → its bundle files by number."""
    others: dict[str, dict[int, str]] = {}
    for name in session.names:
        machine = bundle.parse_machine_file_name(name)
        if machine is not None:
            others.setdefault(machine, {})
        parsed = bundle.parse_bundle_file_name(name)
        if parsed is not None:
            others.setdefault(parsed[0], {})[parsed[1]] = name
    others.pop(session.machine.name, None)
    return others


@sensitive_variables()
def _passphrase_matches(session: _Session, machine: str) -> bool:
    name = bundle.machine_file_name(machine)
    if name not in session.names:
        return True  # not delivered yet: each bundle is checked when opened
    try:
        bundle.read_machine_file(session.folder.read(name), secret=session.secret)
    except OSError, bundle.BundleError:
        return False
    return True


@sensitive_variables()
def _read_checked(session: _Session, machine: str, sequence: int, name: str) -> bundle.Bundle:
    opened = bundle.read_bundle(session.folder.read(name), secret=session.secret)
    if (opened.machine, opened.sequence) != (machine, sequence):
        raise bundle.UnknownBundleFormat
    return opened


@sensitive_variables()
def _record_receipt(session: _Session, opened: bundle.Bundle, *, now: datetime) -> bool:
    machine, sequence = opened.machine, opened.sequence
    own = machine == session.machine.name
    with transaction.atomic():
        received, created = ReceivedBundle.objects.get_or_create(
            machine=machine, sequence=sequence, defaults={"received_at": now}
        )
        if not created:
            return False
        if own:
            # A backup taken during a push can have newer edits that did not travel.
            vault.mark_sent(records.recovered_ids(opened.changes), at=now, bundle=sequence)
            if opened.gives_up is not None:
                mark_declared(machine, first=opened.gives_up, bundle=sequence)
        else:
            taken_hides: dict[str, bool] = {}
            if opened.gives_up is not None:
                # The waiting hides now follow the replacement until it applies.
                taken_hides = give_up_received(
                    machine,
                    first=opened.gives_up,
                    before=sequence,
                    now=now,
                )
            hides = verified_hides(opened)
            for identifier, nsfw in taken_hides.items():
                hides[identifier] = hides.get(identifier, False) or nsfw
            if hides:
                received.pending_hides = hides
                received.taken_hides = taken_hides
                received.save(update_fields=["pending_hides", "taken_hides"])
                enforce_pending_hides()
            requested = opened.asks.get(session.machine.name)
            if requested is not None:
                note_ask(requested, now=now)
    return True


@sensitive_variables()
def _pull_machine(
    session: _Session, machine: str, files: dict[int, str], *, now: datetime
) -> tuple[int, bool]:
    own = machine == session.machine.name
    if not own and not _passphrase_matches(session, machine):
        _set_problem(machine, ProblemKind.OTHER_PASSPHRASE, sequence=None, now=now)
        return 0, False
    sequence = max(last_received_sequence(machine), session.machine.sequence if own else 0) + 1
    received = 0
    stuck = False
    for number, name in sorted(files.items()):
        if number < sequence:
            continue
        if number > sequence and not stuck:
            _set_problem(machine, ProblemKind.GAP, sequence=sequence, now=now)
            stuck = True
            if own:
                break
        try:
            opened = _read_checked(session, machine, number, name)
        except (OSError, bundle.BundleError) as error:
            if number == sequence:
                _set_problem(machine, _opening_problem(error), sequence=sequence, now=now)
                stuck = True
            if own:
                break
            continue
        if number > sequence and (opened.gives_up is None or opened.gives_up > sequence):
            continue
        received += _record_receipt(session, opened, now=now)
        sequence, stuck = number + 1, False
    if stuck:
        return received, False
    # Apply may still need to retry one of the already received files.
    SyncProblem.objects.filter(
        machine=machine,
        kind__in=[ProblemKind.GAP, ProblemKind.OTHER_PASSPHRASE, *_PROBLEM_OF.values()],
    ).delete()
    return received, True


def _opening_problem(error: OSError | bundle.BundleError) -> ProblemKind:
    if isinstance(error, FileNotFoundError):
        return ProblemKind.GAP
    if isinstance(error, OSError):
        return ProblemKind.UNREADABLE
    return _PROBLEM_OF.get(type(error), ProblemKind.UNKNOWN_FORMAT)


def _own_files(session: _Session) -> dict[int, str]:
    machine = session.machine.name
    files = {}
    for name in session.names:
        parsed = bundle.parse_bundle_file_name(name)
        if parsed is not None and parsed[0] == machine:
            files[parsed[1]] = name
    return files


def _receive_own_newer(session: _Session, *, now: datetime) -> tuple[int, bool]:
    with _folder_errors():
        return _pull_machine(session, session.machine.name, _own_files(session), now=now)


def _bundle_numbers(first: int, last: int) -> str:
    return f"{first:06d}" if first == last else f"{first:06d}-{last:06d}"


def _lost_ranges(lost: list[int]) -> tuple[str, ...]:
    first = last = lost[0]
    groups = []
    for number in lost[1:]:
        if number != last + 1:
            groups.append(_bundle_numbers(first, last))
            first = number
        last = number
    groups.append(_bundle_numbers(first, last))
    return tuple(groups)


@sensitive_variables()
def _scan_own(session: _Session, *, through: int) -> tuple[dict[int, bundle.Bundle], list[int]]:
    """Check every known own number above the backup without recording receipts."""
    files = _own_files(session)
    first = max(session.machine.sequence, last_received_sequence(session.machine.name)) + 1
    expected = first
    opened = {}
    lost: list[int] = []
    for sequence in sorted(number for number in files if number >= first):
        lost.extend(range(expected, sequence))
        try:
            opened[sequence] = _read_checked(
                session, session.machine.name, sequence, files[sequence]
            )
        except OSError, bundle.BundleError:
            lost.append(sequence)
        expected = sequence + 1
    lost.extend(range(expected, through + 1))
    return opened, lost


@sensitive_variables()
def _restore_session(*, secret: str) -> _Session:
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    folder = adapters.sync_folder()
    if folder is None:
        raise NoSyncFolder
    with _folder_errors():
        return _Session(machine=machine, secret=secret, folder=folder, names=folder.names())


@sensitive_variables()
def _replay_restore(
    session: _Session, opened: Iterable[bundle.Bundle], *, now: datetime
) -> tuple[str, ...]:
    for received in opened:
        _record_receipt(session, received, now=now)
    _pull(session, now=now)
    apply_received(now=now)
    still_waiting = ReceivedBundle.objects.filter(
        machine=session.machine.name, applied_at__isnull=True
    ).order_by("sequence").values_list("sequence", flat=True)  # fmt: skip
    return tuple(_bundle_numbers(number, number) for number in still_waiting)


@sensitive_variables()
def restore_catchup(*, secret: str, now: datetime, through: int) -> CatchUp:
    """Replay the offline copy only when all known own bundles are available."""
    session = _restore_session(secret=secret)
    opened, lost = _scan_own(session, through=through)
    if lost:
        return CatchUp(lost=_lost_ranges(lost))
    return CatchUp(waiting=_replay_restore(session, opened.values(), now=now))


@sensitive_variables()
def restore_catchup_giving_up(*, secret: str, now: datetime, through: int) -> CatchUp:
    """Replay the intact prefix, keeping only the readable hides from the lost suffix."""
    session = _restore_session(secret=secret)
    opened, lost = _scan_own(session, through=through)
    if not lost:
        return CatchUp(waiting=_replay_restore(session, opened.values(), now=now))
    first, last = lost[0], max(lost[-1], max(opened, default=0))
    give_up_own(first=first, last=last, now=now)
    waiting = _replay_restore(
        session, (row for number, row in opened.items() if number < first), now=now
    )
    if waiting:
        return CatchUp(waiting=waiting)
    # A local hide must descend from the replayed revision, including entries created
    # by the intact prefix. The candidate stays offline throughout catch-up.
    # A clash with the backup can prevent the lost version's sensitivity being read.
    hides = {number: verified_hides(row) for number, row in opened.items() if number >= first}
    finish_own_give_up(first=first, hides=hides)
    return CatchUp(given_up=range(first, last + 1))


@sensitive_variables()
def _pull(session: _Session, *, now: datetime) -> int:
    received = 0
    with _folder_errors():
        for machine, files in sorted(_other_machines(session).items()):
            count, _ = _pull_machine(session, machine, files, now=now)
            received += count
    return received


@sensitive_variables()
def push(*, now: datetime) -> int | None:
    """Seal the waiting changes into the next bundle; its number, or None."""
    return _push(_open_session(now=now), now=now)


@sensitive_variables()
def pull(*, now: datetime) -> int:
    """Receive the other machine's new bundles in order; how many."""
    try:
        session = _open_session(now=now)
    except OtherMachinePassphrase:
        return 0
    return _pull(session, now=now)


# One sync at a time in this process: the timer and the button would otherwise both
# number the next bundle the same (the second write is refused, never overwritten).
_running = threading.Lock()


@sensitive_variables()
def sync_now(*, now: datetime) -> SyncResult:
    """Receive this machine's history before pushing, then pull and apply."""
    if not _running.acquire(blocking=False):
        raise SyncBusy
    try:
        return _sync_now(now=now)
    finally:
        _running.release()


@sensitive_variables()
def _sync_now(*, now: datetime) -> SyncResult:
    machine = Machine.objects.first()
    try:
        session = _open_session(now=now)
        own, complete = _receive_own_newer(session, now=now)
        pending_own = ReceivedBundle.objects.filter(
            machine=session.machine.name, applied_at__isnull=True
        )
        if pending_own.exists():
            received = own + _pull(session, now=now)
            applied = apply_received(now=now)
            sent = _push(session, now=now) if complete and not pending_own.exists() else None
        else:
            sent = _push(session, now=now) if complete else None
            received = own + _pull(session, now=now)
            applied = apply_received(now=now)
        result = SyncResult(sent=sent, received=received, applied=applied)
    except (SameMachineName, PassphraseChanged, SyncFolderFailed) as error:
        if machine is not None:
            _set_problem(machine.name, _OWN_PROBLEMS[type(error)], sequence=None, now=now)
        raise
    SyncProblem.objects.filter(kind__in=[*_OWN_PROBLEMS.values(), ProblemKind.UNEXPECTED]).delete()
    return result


def note_unexpected_failure(*, now: datetime) -> None:
    """An automatic run failed on something not foreseen: kept for admin, never shown
    as more than the fixed message."""
    machine = Machine.objects.first()
    name = "?" if machine is None else machine.name
    _set_problem(name, ProblemKind.UNEXPECTED, sequence=None, now=now)
