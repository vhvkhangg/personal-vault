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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, bundle, records
from apps.sync.models import Machine, ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.services.apply import apply_received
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
def _open_session() -> _Session:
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
        _claim_name(session)
    return session


@sensitive_variables()
def _claim_name(session: _Session) -> None:
    """Leave this machine's sealed id in the folder, or check the one there is ours: the
    same name with another id is a second machine; a file that no longer opens was sealed
    with this machine's earlier passphrase (or, rarely, by a same-named machine)."""
    machine = session.machine
    name = bundle.machine_file_name(machine.name)
    if name not in session.names:
        data = bundle.make_machine_file(
            machine=machine.name, machine_id=machine.machine_id, secret=session.secret
        )
        session.folder.write_new(name, data)
        return
    try:
        found = bundle.read_machine_file(session.folder.read(name), secret=session.secret)
    except bundle.UnreadableBundle:
        # Our own file, sealed with the passphrase this machine used before.
        raise PassphraseChanged from None
    except bundle.BundleError:
        raise SameMachineName from None
    if found != (machine.name, machine.machine_id):
        raise SameMachineName


def _highest_own(session: _Session) -> int:
    own = (bundle.parse_bundle_file_name(name) for name in session.names)
    return max((p[1] for p in own if p is not None and p[0] == session.machine.name), default=0)


@sensitive_variables()
def _push(session: _Session, *, now: datetime) -> int | None:
    change_ids, items = records.unsent_items()
    if not items:
        vault.mark_sent(change_ids, at=now)  # made and deleted before sending: nothing to carry
        return None
    machine = session.machine
    # Past every file of ours too: a bundle written before a crash is never replaced.
    sequence = max(machine.sequence, _highest_own(session)) + 1
    data = bundle.make_bundle(
        items, machine=machine.name, sequence=sequence, now=now, secret=session.secret
    )
    with _folder_errors():
        session.folder.write_new(bundle.bundle_file_name(machine.name, sequence), data)
    # Pattern: Unit of Work. Only once the file is in place; a crash before this line
    # leaves the changes waiting, and the next push sends them again.
    with transaction.atomic():
        vault.mark_sent(change_ids, at=now)
        Machine.objects.filter(pk=machine.pk).update(sequence=sequence, last_push_at=now)
    return sequence


def _set_problem(machine: str, kind: ProblemKind, *, sequence: int | None, now: datetime) -> None:
    SyncProblem.objects.update_or_create(
        machine=machine, defaults={"kind": kind, "sequence": sequence, "seen_at": now}
    )


def _clear_problem(machine: str) -> None:
    SyncProblem.objects.filter(machine=machine).delete()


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
    except bundle.BundleError:
        return False
    return True


@sensitive_variables()
def _pull_machine(session: _Session, machine: str, files: dict[int, str], *, now: datetime) -> int:
    if not _passphrase_matches(session, machine):
        _set_problem(machine, ProblemKind.OTHER_PASSPHRASE, sequence=None, now=now)
        return 0
    done = ReceivedBundle.objects.filter(machine=machine).values_list("sequence", flat=True)
    sequence = max(done, default=0) + 1
    received = 0
    while sequence in files:
        try:
            opened = bundle.read_bundle(session.folder.read(files[sequence]), secret=session.secret)
            if (opened.machine, opened.sequence) != (machine, sequence):
                raise bundle.UnknownBundleFormat
        except bundle.BundleError as error:
            kind = _PROBLEM_OF.get(type(error), ProblemKind.UNKNOWN_FORMAT)
            _set_problem(machine, kind, sequence=sequence, now=now)
            return received
        # Its content stays in the file: slice 4 opens it again to apply it.
        ReceivedBundle.objects.get_or_create(
            machine=machine, sequence=sequence, defaults={"received_at": now}
        )
        received += 1
        sequence += 1
    if any(later > sequence for later in files):
        # Drive may still be delivering it: wait, never skip.
        _set_problem(machine, ProblemKind.GAP, sequence=sequence, now=now)
    else:
        _clear_problem(machine)
    return received


@sensitive_variables()
def _pull(session: _Session, *, now: datetime) -> int:
    received = 0
    with _folder_errors():
        for machine, files in sorted(_other_machines(session).items()):
            received += _pull_machine(session, machine, files, now=now)
    return received


@sensitive_variables()
def push(*, now: datetime) -> int | None:
    """Seal the waiting changes into the next bundle; its number, or None."""
    return _push(_open_session(), now=now)


@sensitive_variables()
def pull(*, now: datetime) -> int:
    """Receive the other machine's new bundles in order; how many."""
    return _pull(_open_session(), now=now)


# One sync at a time in this process: the timer and the button would otherwise both
# number the next bundle the same (the second write is refused, never overwritten).
_running = threading.Lock()


@sensitive_variables()
def sync_now(*, now: datetime) -> SyncResult:
    """Push, pull, then apply. A problem with this machine or the folder is kept for admin."""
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
        session = _open_session()
        sent, received = _push(session, now=now), _pull(session, now=now)
        result = SyncResult(sent=sent, received=received, applied=apply_received(now=now))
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
