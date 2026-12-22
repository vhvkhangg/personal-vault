"""Pull, identity verification and restore catch-up (docs/modules/sync.md → Slices 3, 6, 8-9).

Pull: the other machine's bundles are opened, checked and recorded as received, in order
(slice 4 applies them). Push and pull are the only code that may use `sync.records` and
`sync.bundle` (import-linter allow-lists): they hold every record, PRIVATE ones too, so
the functions that hold the secret or records hide their locals from Django's error
reports (which honour that only when DEBUG is off, as in real use).

They run in PRIVATE mode only: from the admin (a PRIVATE-mode tool) or the owner's
command. Errors are fixed texts, never a record value or the passphrase.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from django.db import DatabaseError, transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, bundle, records
from apps.sync.models import (
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SeenBundle,
    SyncProblem,
    merge_hides,
)
from apps.sync.services.apply import (
    apply_received,
    enforce_pending_hides,
    verified_hides,
    verified_own_hides,
)
from apps.sync.services.lost import (
    declare_give_up,
    drop_superseded_outgoing,
    finish_own_give_up,
    give_up_own,
    give_up_received,
    last_received_sequence,
    mark_asked,
    mark_replayed_declared,
    note_ask,
)
from apps.sync.services.secrets import (
    Keys,
    load_keys,
    require_keys,
)
from apps.sync.services.secrets import (
    NotSetUp as NotSetUp,
)
from apps.sync.services.secrets import (
    SyncError as SyncError,
)
from apps.sync.services.secrets import (
    SyncFolderFailed as SyncFolderFailed,
)
from apps.sync.services.secrets import (
    folder_errors as folder_errors,
)
from apps.vault import services as vault

logger = logging.getLogger("sync.transfer")
_FRESH_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


class NoSyncFolder(SyncError):
    public_message = "Chưa chọn thư mục đồng bộ: mở trang Đồng bộ để chọn."


class SameMachineName(SyncError):
    public_message = "Một máy khác cũng dùng tên máy này: đổi tên khác ở trang Đồng bộ."


class PassphraseChanged(SyncError):
    public_message = (
        "Chưa mở được file nhận diện của máy này bằng các chìa khóa đang có. Google Drive "
        "đang tải thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào "
        "thư mục đồng bộ."
    )


class OtherMachinePassphrase(SyncError):
    public_message = (
        "Chưa mở được dữ liệu của máy kia bằng các chìa khóa đang có. Google Drive đang "
        "tải thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư "
        "mục đồng bộ."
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


class SupersededBackup(SyncError):
    public_message = (
        "Bản sao lưu này được tạo trước khi máy này gửi một gói khác cùng số {sequence}. "
        "Hãy chọn bản sao lưu mới hơn."
    )

    def __init__(self, sequence: int) -> None:
        self.public_message = type(self).public_message.format(sequence=sequence)
        super().__init__(self.public_message)


class OutgoingFileState(StrEnum):
    ABSENT = "absent"
    SAME = "same"
    ANOTHER_BUNDLE = "another_bundle"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class CatchUp:
    lost: tuple[str, ...] = ()
    waiting: tuple[str, ...] = ()
    given_up: range = range(0)


@dataclass(frozen=True)
class Session:
    machine: Machine
    keys: Keys
    folder: adapters.SyncFolder
    names: list[str]


def base_dir() -> Path:
    """The sync base folder, for a module that keeps its own files beside `PV-Sync`."""
    with folder_errors():
        base = adapters.sync_base_dir()
    if base is None:
        raise NoSyncFolder
    return base


def require_folder() -> adapters.SyncFolder:
    """`PV-Sync`, or the error that says why there is none: never chosen, or gone."""
    with folder_errors():
        folder = adapters.sync_folder()
    if folder is None:
        raise NoSyncFolder
    return folder


@sensitive_variables()
def open_session(*, now: datetime) -> Session:
    """This machine, set up, with its name claimed in the folder."""
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    folder = require_folder()  # before the keys: a gone folder also hides the key files
    loaded = require_keys()
    with folder_errors():
        session = Session(machine=machine, keys=loaded, folder=folder, names=folder.names())
        _claim_name(session, now=now)
    return session


def claimed_machine_names(folder: adapters.SyncFolder) -> set[str]:
    """Machine names that already have an identity file in `PV-Sync`."""
    return {
        machine
        for name in folder.names()
        if (machine := bundle.parse_machine_file_name(name)) is not None
    }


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
        try:
            folder = adapters.sync_folder()
        except OSError:
            return IdentityCheck(IdentityCheckStatus.UNREADABLE)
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
        set_problem(check.machine, ProblemKind.OTHER_PASSPHRASE, sequence=None, now=now)
        raise OtherMachinePassphrase


@sensitive_variables()
def check_sealing_passphrase(machine: Machine, *, secret: str) -> None:
    """Verify this machine's own identity file (when present) or peer files before sealing."""
    with folder_errors():
        folder = adapters.sync_folder()
        if folder is None:
            return
        names = folder.names()
        if bundle.machine_file_name(machine.name) in names:
            _check_machine_claim(folder, machine.name, machine.machine_id, secret=secret)
            return
        _check_peer_identities(
            secret, folder=folder, names=names, own=machine.name, now=vault.clock.now()
        )


@sensitive_variables()
def _claim_name(session: Session, *, now: datetime) -> None:
    """Leave this machine's sealed id in the folder, or check the one there is ours: the
    same name with another id is a second machine; a file that no longer opens was sealed
    with a key not currently available (or, rarely, by a same-named machine)."""
    machine = session.machine
    name = bundle.machine_file_name(machine.name)
    if name not in session.names:
        _check_peer_identities(
            session.keys.ring,
            folder=session.folder,
            names=session.names,
            own=machine.name,
            now=now,
        )
        if session.keys.sealing is None:
            raise SyncFolderFailed
        data = bundle.make_machine_file(
            machine=machine.name, machine_id=machine.machine_id, secret=session.keys.sealing
        )
        session.folder.write_new(name, data)
        return
    _check_machine_claim(session.folder, machine.name, machine.machine_id, secret=session.keys.ring)


@sensitive_variables()
def _check_machine_claim(
    folder: adapters.SyncFolder, machine: str, machine_id: UUID, *, secret: str
) -> None:
    try:
        found = bundle.read_machine_file(
            folder.read(bundle.machine_file_name(machine)), secret=secret
        )
    except bundle.UnreadableBundle:
        # Our own file, sealed with a key not currently available.
        raise PassphraseChanged from None
    except bundle.BundleError:
        raise SameMachineName from None
    if found != (machine, machine_id):
        raise SameMachineName


@sensitive_variables()
def holds_machine(
    folder: adapters.SyncFolder, machine: str, machine_id: UUID, *, secret: str
) -> bool:
    """Whether `folder` has this machine's identity file, checked to be ours; an `OSError`
    surfaces."""
    if bundle.machine_file_name(machine) not in folder.names():
        return False
    _check_machine_claim(folder, machine, machine_id, secret=secret)
    return True


@sensitive_variables()
def claim_backup_owner(machine: Machine, *, keys: Keys, now: datetime) -> None:
    folder = require_folder()
    with folder_errors():
        _claim_name(
            Session(machine=machine, keys=keys, folder=folder, names=folder.names()), now=now
        )


@sensitive_variables()
def check_restored_owner(machine: str, machine_id: UUID, *, secret: str) -> bool:
    folder = require_folder()
    with folder_errors():
        return holds_machine(folder, machine, machine_id, secret=secret)


def highest_own(session: Session) -> int:
    return max(_own_files(session), default=0)


def set_problem(machine: str, kind: ProblemKind, *, sequence: int | None, now: datetime) -> None:
    SyncProblem.objects.update_or_create(
        machine=machine, defaults={"kind": kind, "sequence": sequence, "seen_at": now}
    )


_PROBLEM_OF = {
    bundle.UnreadableBundle: ProblemKind.UNREADABLE,
    bundle.UnknownBundleFormat: ProblemKind.UNKNOWN_FORMAT,
    bundle.NewerSchema: ProblemKind.NEWER_APP,
}


def _other_machines(session: Session) -> dict[str, dict[int, str]]:
    """Each other machine seen in the folder or read-ahead table → its bundle files by number."""
    others: dict[str, dict[int, str]] = {}
    for name in session.names:
        machine = bundle.parse_machine_file_name(name)
        if machine is not None:
            others.setdefault(machine, {})
        parsed = bundle.parse_bundle_file_name(name)
        if parsed is not None:
            others.setdefault(parsed[0], {})[parsed[1]] = name
    for machine in SeenBundle.objects.values_list("machine", flat=True).distinct():
        others.setdefault(machine, {})
    others.pop(session.machine.name, None)
    return others


@sensitive_variables()
def _passphrase_matches(session: Session, machine: str) -> bool:
    name = bundle.machine_file_name(machine)
    if name not in session.names:
        return True  # not delivered yet: each bundle is checked when opened
    try:
        bundle.read_machine_file(session.folder.read(name), secret=session.keys.ring)
    except OSError, bundle.BundleError:
        return False
    return True


@sensitive_variables()
def _open_checked(data: bytes, *, machine: str, sequence: int, secret: str) -> bundle.Bundle:
    opened = bundle.read_bundle(data, secret=secret)
    if (opened.machine, opened.sequence) != (machine, sequence):
        raise bundle.UnknownBundleFormat
    return opened


@sensitive_variables()
def _read_checked(session: Session, machine: str, sequence: int, name: str) -> bundle.Bundle:
    return _open_checked(
        session.folder.read(name), machine=machine, sequence=sequence, secret=session.keys.ring
    )


@sensitive_variables()
def _save_seen(opened: bundle.Bundle, *, digest: str) -> None:
    """Remember a readable peer bundle seen ahead of a gap, without receiving it."""
    with transaction.atomic():
        if opened.sequence <= last_received_sequence(opened.machine):
            return
        found = verified_hides(opened)
        seen = SeenBundle.objects.filter(machine=opened.machine, sequence=opened.sequence).first()
        if seen is None:
            SeenBundle.objects.create(
                machine=opened.machine,
                sequence=opened.sequence,
                digest=digest,
                gives_up=opened.gives_up,
                hides=found,
            )
        else:
            if seen.digest != digest:
                seen.replaced = True
            seen.digest = digest
            seen.gives_up = opened.gives_up
            seen.hides = merge_hides(seen.hides, found)
            seen.save(update_fields=["digest", "gives_up", "hides", "replaced"])
        enforce_pending_hides()


@sensitive_variables()
def _read_ahead_one(
    session: Session,
    *,
    machine: str,
    number: int,
    name: str,
    gap: int | None = None,
) -> tuple[bool, tuple[bundle.Bundle, str] | None]:
    """Read, digest, open and save one peer file.

    Returns `(ok, closed)` where `ok` is False when the file could not be opened and
    `closed` is `(opened, digest)` when `gap` was given and this file closes it.
    """
    try:
        data = session.folder.read(name)
    except OSError:
        return False, None
    digest = sha256(data).hexdigest()
    seen = SeenBundle.objects.filter(machine=machine, sequence=number).first()
    if (
        seen is not None
        and seen.digest == digest
        and (gap is None or seen.gives_up is None or seen.gives_up > gap)
    ):
        return True, None
    try:
        opened = _open_checked(data, machine=machine, sequence=number, secret=session.keys.ring)
    except bundle.BundleError:
        return False, None
    if gap is not None and opened.gives_up is not None and opened.gives_up <= gap:
        return True, (opened, digest)
    _save_seen(opened, digest=digest)
    return True, None


@sensitive_variables()
def _read_ahead_machine(session: Session, machine: str, files: dict[int, str]) -> None:
    """Read a peer's unreceived files in order to save hides, stopping at the first failure."""
    sequence = last_received_sequence(machine) + 1
    for number, name in sorted(files.items()):
        if number < sequence:
            continue
        ok, _ = _read_ahead_one(session, machine=machine, number=number, name=name)
        if not ok:
            break


@sensitive_variables()
def read_ahead_others() -> None:
    """Best-effort hide read-ahead for every peer when sync stops on a SyncError."""
    try:
        machine = Machine.objects.first()
        loaded = load_keys()
        folder = adapters.sync_folder()
        if machine is None or loaded is None or folder is None:
            return
        names = folder.readable_names()
        session = Session(machine=machine, keys=loaded, folder=folder, names=names)
        others = _other_machines(session)
    except OSError, DatabaseError:
        logger.warning("read-ahead skipped: could not read sync state or folder")
        return
    for peer, files in sorted(others.items()):
        try:
            _read_ahead_machine(session, peer, files)
        except DatabaseError:
            logger.warning("read-ahead stopped for %s", peer)


def _waiting_in_range(machine: str, *, first: int, before: int) -> set[int]:
    return set(
        ReceivedBundle.objects.filter(
            machine=machine,
            sequence__gte=first,
            sequence__lt=before,
            applied_at__isnull=True,
        ).values_list("sequence", flat=True)
    )


@sensitive_variables()
def _read_ahead_after(session: Session, machine: str, files: dict[int, str], *, after: int) -> None:
    """Save hides from readable peer files above `after` before an early apply runs."""
    for number, name in sorted(files.items()):
        if number <= after:
            continue
        _read_ahead_one(session, machine=machine, number=number, name=name)


@sensitive_variables()
def _open_bundle_file(
    session: Session, *, machine: str, number: int, name: str
) -> tuple[bundle.Bundle, str]:
    """Read, check and digest one bundle file."""
    data = session.folder.read(name)
    opened = _open_checked(data, machine=machine, sequence=number, secret=session.keys.ring)
    return opened, sha256(data).hexdigest()


@sensitive_variables()
def _record_receipt(
    session: Session,
    opened: bundle.Bundle,
    *,
    digest: str | None = None,
    now: datetime,
    tried_waiting: Collection[int] = (),
) -> bool:
    machine, sequence = opened.machine, opened.sequence
    own = machine == session.machine.name
    with transaction.atomic():
        if not own:
            if sequence <= last_received_sequence(machine):
                return False
            if opened.gives_up is not None:
                still_waiting = _waiting_in_range(machine, first=opened.gives_up, before=sequence)
                if not still_waiting <= set(tried_waiting):
                    if digest is not None:
                        _save_seen(opened, digest=digest)
                    return False
        received, created = ReceivedBundle.objects.get_or_create(
            machine=machine, sequence=sequence, defaults={"received_at": now}
        )
        if not created:
            return False
        if own:
            # A backup taken during a push can have newer edits that did not travel.
            vault.mark_sent(records.recovered_ids(opened.changes), at=now, bundle=sequence)
            if opened.gives_up is not None:
                mark_replayed_declared(machine, first=opened.gives_up, bundle=sequence)
            if opened.asks:
                mark_asked(opened.asks, bundle=sequence)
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
            seen = SeenBundle.objects.filter(machine=machine, sequence=sequence).first()
            replaced = seen is not None and (seen.replaced or seen.digest != digest)
            seen_hides = seen.hides if seen is not None and replaced else {}
            if seen is not None:
                seen.delete()
            own_hides = verified_hides(opened)
            dropped_seen = {
                key: nsfw
                for key, nsfw in seen_hides.items()
                if key not in own_hides or (nsfw and not own_hides[key])
            }
            taken_hides = merge_hides(taken_hides, dropped_seen)
            hides = merge_hides(own_hides, taken_hides)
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
    session: Session, machine: str, files: dict[int, str], *, now: datetime
) -> tuple[int, int, bool]:
    own = machine == session.machine.name
    if not own and not _passphrase_matches(session, machine):
        _read_ahead_machine(session, machine, files)
        set_problem(machine, ProblemKind.OTHER_PASSPHRASE, sequence=None, now=now)
        return 0, 0, False
    sequence = max(last_received_sequence(machine), session.machine.sequence if own else 0) + 1
    received = 0
    applied = 0
    stuck = False
    for number, name in sorted(files.items()):
        if number < sequence:
            continue
        if number > sequence and not stuck:
            set_problem(machine, ProblemKind.GAP, sequence=sequence, now=now)
            stuck = True
        if number > sequence:
            if own:
                try:
                    opened, digest = _open_bundle_file(
                        session, machine=machine, number=number, name=name
                    )
                except OSError, bundle.BundleError:
                    continue
                if opened.gives_up is None or opened.gives_up > sequence:
                    break
            else:
                _, found = _read_ahead_one(
                    session, machine=machine, number=number, name=name, gap=sequence
                )
                if found is None:
                    continue
                opened, digest = found
        else:
            try:
                opened, digest = _open_bundle_file(
                    session, machine=machine, number=number, name=name
                )
            except (OSError, bundle.BundleError) as error:
                set_problem(machine, _opening_problem(error), sequence=sequence, now=now)
                stuck = True
                continue
        tried: set[int] = set()
        if not own and opened.gives_up is not None and number > last_received_sequence(machine):
            waiting = _waiting_in_range(machine, first=opened.gives_up, before=number)
            if waiting:
                _save_seen(opened, digest=digest)
                _read_ahead_after(session, machine, files, after=number)
                # apply_received applies every machine's waiting bundles; only two machines
                # are expected, so only this peer's later files need reading first.
                applied += apply_received(now=now)
                tried = waiting
        if not _record_receipt(session, opened, digest=digest, now=now, tried_waiting=tried):
            if not own:
                _read_ahead_after(session, machine, files, after=number)
            return received, applied, False
        received += 1
        sequence, stuck = number + 1, False
    if stuck:
        return received, applied, False
    if not own and SeenBundle.objects.filter(machine=machine, sequence__gte=sequence).exists():
        set_problem(machine, ProblemKind.GAP, sequence=sequence, now=now)
        return received, applied, False
    # Apply may still need to retry one of the already received files.
    SyncProblem.objects.filter(
        machine=machine,
        kind__in=[ProblemKind.GAP, ProblemKind.OTHER_PASSPHRASE, *_PROBLEM_OF.values()],
    ).delete()
    return received, applied, True


def _opening_problem(error: OSError | bundle.BundleError) -> ProblemKind:
    if isinstance(error, FileNotFoundError):
        return ProblemKind.GAP
    if isinstance(error, OSError):
        return ProblemKind.UNREADABLE
    return _PROBLEM_OF.get(type(error), ProblemKind.UNKNOWN_FORMAT)


def _own_files(session: Session) -> dict[int, str]:
    machine = session.machine.name
    files = {}
    for name in session.names:
        parsed = bundle.parse_bundle_file_name(name)
        if parsed is not None and parsed[0] == machine:
            files[parsed[1]] = name
    return files


def receive_own_newer(session: Session, *, now: datetime) -> tuple[int, bool]:
    with folder_errors():
        received, _, complete = _pull_machine(
            session, session.machine.name, _own_files(session), now=now
        )
        return received, complete


def _lost_ranges(
    lost: Sequence[tuple[int, int]], *, through: int, highest_opened: int
) -> tuple[str, ...]:
    groups: list[str] = []
    for index, (first, last) in enumerate(lost):
        if first == last:
            groups.append(f"{first:06d}")
        elif index == len(lost) - 1 and last == through and last > highest_opened:
            groups.append(f"từ {first:06d} trở đi")
        else:
            groups.append(f"{first:06d}-{last:06d}")
    return tuple(groups)


@sensitive_variables()
def _scan_own(
    session: Session, *, through: int
) -> tuple[dict[int, bundle.Bundle], list[tuple[int, int]]]:
    """Check every known own number above the backup without recording receipts."""
    files = _own_files(session)
    first = max(session.machine.sequence, last_received_sequence(session.machine.name)) + 1
    expected = first
    opened: dict[int, bundle.Bundle] = {}
    lost: list[tuple[int, int]] = []
    run_start: int | None = None
    for sequence in sorted(number for number in files if number >= first):
        if sequence > expected and run_start is None:
            run_start = expected
        try:
            row = _read_checked(session, session.machine.name, sequence, files[sequence])
        except OSError, bundle.BundleError:
            if run_start is None:
                run_start = sequence
        else:
            if run_start is not None and (row.gives_up is None or row.gives_up > run_start):
                declared_from = sequence if row.gives_up is None else min(sequence, row.gives_up)
                lost.append((run_start, declared_from - 1))
            run_start = None
            opened[sequence] = row
        expected = sequence + 1
    if expected <= through:
        lost.append((expected if run_start is None else run_start, through))
    elif run_start is not None:
        lost.append((run_start, expected - 1))
    return opened, lost


def _set_fresh_from(session: Session, *, now: datetime, through: int) -> None:
    machine = Machine.objects.get(pk=session.machine.pk)
    known = max(
        machine.sequence,
        last_received_sequence(machine.name),
        highest_own(session),
        through,
    )
    seconds = (now.astimezone(UTC) - _FRESH_EPOCH) // timedelta(seconds=1)
    Machine.objects.filter(pk=machine.pk).update(fresh_from=max(seconds, known + 1))


@sensitive_variables()
def _finish_restore(session: Session, *, now: datetime, through: int) -> None:
    waiting = OutgoingBundle.objects.order_by("sequence").first()
    if waiting is not None:
        state = inspect_outgoing_file(
            session.folder,
            machine=session.machine.name,
            sequence=waiting.sequence,
            data=bytes(waiting.data),
            secret=session.keys.ring,
        )
        if state is OutgoingFileState.ABSENT:
            with transaction.atomic():
                OutgoingBundle.objects.filter(pk=waiting.sequence).delete()
                declare_give_up(waiting.sequence, asked_at=None)
    _set_fresh_from(session, now=now, through=through)


@sensitive_variables()
def _restore_session(*, secret: str) -> Session:
    machine = Machine.objects.first()
    if machine is None:
        raise NotSetUp
    folder = require_folder()
    with folder_errors():
        return Session(
            machine=machine,
            keys=Keys(ring=secret, sealing=None),
            folder=folder,
            names=folder.names(),
        )


@sensitive_variables()
def _replay_restore(
    session: Session, opened: Iterable[bundle.Bundle], *, now: datetime
) -> tuple[str, ...]:
    for received in opened:
        _record_receipt(session, received, now=now)
    pull_others(session, now=now)
    apply_received(now=now)
    still_waiting = ReceivedBundle.objects.filter(
        machine=session.machine.name, applied_at__isnull=True
    ).order_by("sequence").values_list("sequence", flat=True)  # fmt: skip
    return tuple(f"{number:06d}" for number in still_waiting)


@sensitive_variables("secret", "data", "existing", "opened")
def inspect_outgoing_file(
    folder: adapters.SyncFolder,
    *,
    machine: str,
    sequence: int,
    data: bytes,
    secret: str,
) -> OutgoingFileState:
    """Compare PV-Sync's file for `(machine, sequence)` with waiting bundle `data`."""
    name = bundle.bundle_file_name(machine, sequence)
    with folder_errors():
        try:
            existing = folder.read(name)
        except FileNotFoundError:
            return OutgoingFileState.ABSENT
    if existing == data:
        return OutgoingFileState.SAME
    try:
        opened = bundle.read_bundle(existing, secret=secret)
    except bundle.BundleError:
        return OutgoingFileState.UNREADABLE
    if (opened.machine, opened.sequence) != (machine, sequence):
        return OutgoingFileState.UNREADABLE
    return OutgoingFileState.ANOTHER_BUNDLE


@sensitive_variables()
def deliver_offline_outgoing(machine: str, *, sequence: int, data: bytes, secret: str) -> None:
    """Deliver a finished push left in the live DB to PV-Sync before restore catch-up.

    Same bytes already present: no-op. Another bundle of ours at the same number: refuse
    with SameMachineName. Unreadable file at the same number: leave it alone so catch-up
    reports that number lost as usual.
    """
    folder = require_folder()
    state = inspect_outgoing_file(
        folder, machine=machine, sequence=sequence, data=data, secret=secret
    )
    if state is OutgoingFileState.ANOTHER_BUNDLE:
        raise SameMachineName
    if state in (OutgoingFileState.SAME, OutgoingFileState.UNREADABLE):
        return
    name = bundle.bundle_file_name(machine, sequence)
    with folder_errors():
        try:
            folder.write_new(name, data)
        except FileExistsError:
            race = inspect_outgoing_file(
                folder, machine=machine, sequence=sequence, data=data, secret=secret
            )
            if race is OutgoingFileState.ANOTHER_BUNDLE:
                raise SameMachineName from None
            if race is OutgoingFileState.ABSENT:
                raise SyncFolderFailed from None


@sensitive_variables()
def _check_copy_outgoing(session: Session) -> None:
    """Refuse restoring a copy whose waiting bundle N was superseded in PV-Sync."""
    waiting = OutgoingBundle.objects.order_by("sequence").first()
    if waiting is None:
        return
    state = inspect_outgoing_file(
        session.folder,
        machine=session.machine.name,
        sequence=waiting.sequence,
        data=bytes(waiting.data),
        secret=session.keys.ring,
    )
    if state is OutgoingFileState.ANOTHER_BUNDLE:
        raise SupersededBackup(waiting.sequence)


@sensitive_variables()
def restore_catchup(*, secret: str, now: datetime, through: int) -> CatchUp:
    """Replay the offline copy only when all known own bundles are available."""
    session = _restore_session(secret=secret)
    _check_copy_outgoing(session)
    opened, lost = _scan_own(session, through=through)
    if lost:
        return CatchUp(
            lost=_lost_ranges(lost, through=through, highest_opened=max(opened, default=0))
        )
    waiting = _replay_restore(session, opened.values(), now=now)
    if waiting:
        return CatchUp(waiting=waiting)
    _finish_restore(session, now=now, through=through)
    return CatchUp()


@sensitive_variables()
def restore_catchup_giving_up(*, secret: str, now: datetime, through: int) -> CatchUp:
    """Replay the intact prefix, keeping only the readable hides from the lost suffix."""
    session = _restore_session(secret=secret)
    _check_copy_outgoing(session)
    opened, lost = _scan_own(session, through=through)
    if not lost:
        waiting = _replay_restore(session, opened.values(), now=now)
        if waiting:
            return CatchUp(waiting=waiting)
        _finish_restore(session, now=now, through=through)
        return CatchUp()
    first = lost[0][0]
    last = max(lost[-1][1], max(opened, default=0))
    readable = [number for number in opened if number >= first]
    give_up_own(readable=readable, last=last, now=now)
    waiting = _replay_restore(
        session, (row for number, row in opened.items() if number < first), now=now
    )
    if waiting:
        return CatchUp(waiting=waiting)
    # A local hide must descend from the replayed revision, including entries created
    # by the intact prefix. The candidate stays offline throughout catch-up.
    # A clash with the backup can prevent the lost version's sensitivity being read.
    hides = {number: verified_own_hides(row) for number, row in opened.items() if number >= first}
    finish_own_give_up(first=first, hides=hides)
    for number, row in opened.items():
        if number >= first and row.gives_up is not None:
            drop_superseded_outgoing(session.machine.name, first=row.gives_up, before=number)
    _finish_restore(session, now=now, through=through)
    return CatchUp(given_up=range(first, last + 1))


@sensitive_variables()
def pull_others(session: Session, *, now: datetime) -> tuple[int, int]:
    received = 0
    applied = 0
    with folder_errors():
        for machine, files in sorted(_other_machines(session).items()):
            count, pre_applied, _ = _pull_machine(session, machine, files, now=now)
            received += count
            applied += pre_applied
    return received, applied


@sensitive_variables()
def pull(*, now: datetime) -> int:
    """Receive the other machine's new bundles in order; how many."""
    try:
        session = open_session(now=now)
    except OtherMachinePassphrase:
        read_ahead_others()
        return 0
    received, _ = pull_others(session, now=now)
    return received


def note_unexpected_failure(*, now: datetime) -> None:
    """An automatic run failed on something not foreseen: kept for admin, never shown
    as more than the fixed message."""
    machine = Machine.objects.first()
    name = "?" if machine is None else machine.name
    set_problem(name, ProblemKind.UNEXPECTED, sequence=None, now=now)
