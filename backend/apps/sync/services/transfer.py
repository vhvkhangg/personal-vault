"""Pull, identity verification and restore catch-up (docs/modules/sync.md → Slices 3, 6, 8-9).

Pull: the other machine's bundles are opened, checked and recorded as received, in order
(slice 4 applies them). Push and pull are the only code that may use `sync.records` and
`sync.bundle` (import-linter allow-lists): they hold every record, NSFW ones too, so
the functions that hold the secret or records hide their locals from Django's error
reports (which honour that only when DEBUG is off, as in real use).

They run from the admin, with or without the PIN, the timer or the owner's command, and
carry every record whatever the mode. Errors are fixed texts, never a record value or a key.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, backups, bundle, records
from apps.sync.models import (
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SeenBundle,
    SyncProblem,
)
from apps.sync.services.apply import apply_received
from apps.sync.services.lost import (
    declare_give_up,
    drop_superseded_outgoing,
    give_up_own,
    give_up_received,
    last_received_sequence,
    mark_asked,
    mark_replayed_declared,
    note_ask,
)
from apps.sync.services.secrets import (
    Keys,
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

_FRESH_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


class NoSyncFolder(SyncError):
    public_message = "Chưa chọn thư mục đồng bộ: mở trang Đồng bộ để chọn."


class SameMachineName(SyncError):
    public_message = "Một máy khác cũng dùng tên máy này: đổi tên khác ở trang Đồng bộ."


class NoIdentityFile(SyncError):
    """Without the old database only this file tells the machine of a backup from another
    one of the same name."""

    public_message = (
        "Chưa thấy file {file} trong thư mục PV-Sync. Đợi Google Drive tải xong rồi thử lại; "
        "nếu file đã bị xóa, lấy lại từ thùng rác của Google Drive."
    )

    def __init__(self, machine: str) -> None:
        self.public_message = type(self).public_message.format(
            file=bundle.machine_file_name(machine)
        )
        super().__init__(self.public_message)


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


class NewerOwnBundle(SyncError):
    """A later bundle of this machine was made by a newer app: readable after an update, so
    never offered as lost."""

    public_message = "Có gói đồng bộ do phiên bản app mới hơn tạo; hãy cập nhật app trước."


class OutgoingFileState(StrEnum):
    ABSENT = "absent"
    SAME = "same"
    ANOTHER_BUNDLE = "another_bundle"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class CatchUp:
    lost: tuple[str, ...] = ()
    lost_runs: tuple[tuple[int, int], ...] = ()  # the same, as (first, last)
    waiting: tuple[str, ...] = ()
    given_up: range = range(0)


@dataclass(frozen=True)
class Session:
    machine: Machine
    keys: Keys
    folder: adapters.SyncFolder
    names: list[str]
    had_identity: bool = False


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
        names = folder.names()
        session = Session(
            machine=machine,
            keys=loaded,
            folder=folder,
            names=names,
            had_identity=bundle.machine_file_name(machine.name) in names,
        )
        _claim_name(session, now=now)
    return session


def claimed_in_names(names: Iterable[str]) -> set[str]:
    """Machine names with an identity file among `names`."""
    return {
        machine for name in names if (machine := bundle.parse_machine_file_name(name)) is not None
    }


def claimed_machine_names(folder: adapters.SyncFolder) -> set[str]:
    """Machine names that already have an identity file in `PV-Sync`."""
    return claimed_in_names(folder.names())


def used_machine_names(base: Path, *, sync_names: Iterable[str] | None = None) -> set[str]:
    """Machine names used by an identity file or bundle in `PV-Sync`, or a backup in `PV-Backup`.
    A missing folder gives none; an unreadable one raises `OSError`."""
    pv_sync = (
        adapters.SyncFolder(base / adapters.FOLDER_NAME).names()
        if sync_names is None
        else sync_names
    )
    found: set[str] = set()
    for name in pv_sync:
        if (machine := bundle.parse_machine_file_name(name)) is not None:
            found.add(machine)
        elif (parsed := bundle.parse_bundle_file_name(name)) is not None:
            found.add(parsed[0])
    pv_backup = adapters.SyncFolder(base / adapters.BACKUP_FOLDER_NAME).names()
    for name in pv_backup:
        if (backup_parsed := backups.parse_backup_name(name)) is not None:
            found.add(backup_parsed[0])
    return found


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


def _has_never_used_folder(machine: Machine) -> bool:
    return (
        machine.sequence == 0
        and machine.fresh_from == 0
        and machine.last_backup_at is None
        and last_received_sequence(machine.name) == 0
    )


@sensitive_variables()
def _claim_name(session: Session, *, now: datetime) -> None:
    """Leave this machine's sealed id in the folder, or check the one there is ours: the
    same name with another id is a second machine; a file that no longer opens was sealed
    with a key not currently available (or, rarely, by a same-named machine)."""
    machine = session.machine
    name = bundle.machine_file_name(machine.name)
    if name not in session.names:
        if _has_never_used_folder(machine) and machine.name in used_machine_names(
            session.folder.path.parent, sync_names=session.names
        ):
            raise SameMachineName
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
    """Each other machine known from the folder or a bundle seen past a gap → its bundle
    files by number."""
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
    """Remember a readable peer bundle seen past a gap, without receiving it."""
    with transaction.atomic():
        if opened.sequence <= last_received_sequence(opened.machine):
            return  # received by another sync meanwhile
        SeenBundle.objects.update_or_create(
            machine=opened.machine,
            sequence=opened.sequence,
            defaults={"digest": digest, "gives_up": opened.gives_up},
        )


@sensitive_variables()
def _closing_bundle(
    session: Session, machine: str, number: int, name: str, *, gap: int
) -> bundle.Bundle | None:
    """The peer bundle in this file when it gives up `gap`. Every readable one is remembered:
    an unchanged file that closes nothing is not opened again, and the gap stays known if the
    app stops before the receipt and the file then vanishes."""
    try:
        data = session.folder.read(name)
    except OSError:
        return None
    digest = sha256(data).hexdigest()
    seen = SeenBundle.objects.filter(machine=machine, sequence=number, digest=digest).first()
    if seen is not None and (seen.gives_up is None or seen.gives_up > gap):
        return None
    try:
        opened = _open_checked(data, machine=machine, sequence=number, secret=session.keys.ring)
    except bundle.BundleError:
        return None
    _save_seen(opened, digest=digest)
    if opened.gives_up is not None and opened.gives_up <= gap:
        return opened
    return None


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
def _record_receipt(
    session: Session, opened: bundle.Bundle, *, now: datetime, tried_waiting: Collection[int] = ()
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
                    return False
        _, created = ReceivedBundle.objects.get_or_create(
            machine=machine, sequence=sequence, defaults={"received_at": now}
        )
        if not created:
            return False
        if own:
            # A backup taken during a push can have newer edits that did not travel.
            vault.mark_sent(records.recovered_ids(opened.changes), at=now, bundle=sequence)
            if opened.gives_up is not None:
                mark_replayed_declared(machine, first=opened.gives_up, bundle=sequence, at=now)
            if opened.asks:
                mark_asked(opened.asks, bundle=sequence)
        else:
            if opened.gives_up is not None:
                give_up_received(machine, first=opened.gives_up, before=sequence, now=now)
            SeenBundle.objects.filter(machine=machine, sequence__lte=sequence).delete()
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
                    opened = _read_checked(session, machine, number, name)
                except OSError, bundle.BundleError:
                    continue
                if opened.gives_up is None or opened.gives_up > sequence:
                    break
            else:
                closing = _closing_bundle(session, machine, number, name, gap=sequence)
                if closing is None:
                    continue
                opened = closing
        else:
            try:
                opened = _read_checked(session, machine, number, name)
            except (OSError, bundle.BundleError) as error:
                set_problem(machine, _opening_problem(error), sequence=sequence, now=now)
                stuck = True
                continue
        tried: set[int] = set()
        if not own and opened.gives_up is not None and number > last_received_sequence(machine):
            waiting = _waiting_in_range(machine, first=opened.gives_up, before=number)
            if waiting:  # what can still apply does, before the range is closed
                applied += apply_received(now=now)
                tried = waiting
        if not _record_receipt(session, opened, now=now, tried_waiting=tried):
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


def _own_files_in(names: Iterable[str], machine: str) -> dict[int, str]:
    files = {}
    for name in names:
        parsed = bundle.parse_bundle_file_name(name)
        if parsed is not None and parsed[0] == machine:
            files[parsed[1]] = name
    return files


def _own_files(session: Session) -> dict[int, str]:
    return _own_files_in(session.names, session.machine.name)


def highest_own_in(folder: adapters.SyncFolder, machine: str) -> int:
    return max(_own_files_in(folder.names(), machine), default=0)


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
        except bundle.NewerSchema:
            raise NewerOwnBundle from None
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
def _is_bundle_of(machine: str, sequence: int, data: bytes, *, secret: str) -> bool:
    try:
        _open_checked(data, machine=machine, sequence=sequence, secret=secret)
    except bundle.NewerSchema:
        raise NewerOwnBundle from None
    except bundle.BundleError:
        return False
    return True


def has_own_file(machine: str, sequence: int) -> bool:
    """Whether `PV-Sync` lists this bundle, readable or not."""
    folder = require_folder()
    with folder_errors():
        return bundle.bundle_file_name(machine, sequence) in folder.names()


@sensitive_variables()
def deliver_offline_outgoing(machine: str, *, sequence: int, data: bytes, secret: str) -> bool:
    """Deliver a finished push left in the live DB to PV-Sync before restore catch-up.

    Runs in the copy's connection, once migrated: telling one bundle from another reads the
    applied migrations, and those of the live database may be damaged. False when `data` is
    not known to be this machine's bundle `sequence` (SQLite reads a bad page inside a row
    without an error): it is then neither compared nor sent.

    Another bundle in the copy under this number: SupersededBackup. Same bytes already in
    PV-Sync: no-op. Another bundle of ours there: SameMachineName. Unreadable file there:
    leave it alone so catch-up reports that number lost as usual.
    """
    if not _is_bundle_of(machine, sequence, data, secret=secret):
        return False
    in_copy = OutgoingBundle.objects.filter(sequence=sequence).first()
    if in_copy is not None and bytes(in_copy.data) != data:
        raise SupersededBackup(sequence)
    _deliver(machine, sequence=sequence, data=data, secret=secret)
    return True


@sensitive_variables()
def _deliver(machine: str, *, sequence: int, data: bytes, secret: str) -> None:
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
            lost=_lost_ranges(lost, through=through, highest_opened=max(opened, default=0)),
            lost_runs=tuple(lost),
        )
    waiting = _replay_restore(session, opened.values(), now=now)
    if waiting:
        return CatchUp(waiting=waiting)
    _finish_restore(session, now=now, through=through)
    return CatchUp()


@sensitive_variables()
def restore_catchup_giving_up(*, secret: str, now: datetime, through: int) -> CatchUp:
    """Replay the intact prefix and declare the rest lost: the other machine sends back
    what it had applied of it."""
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
    declare_give_up(first, asked_at=None)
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
        return 0  # the problem is already shown in sync status
    received, _ = pull_others(session, now=now)
    return received


def note_unexpected_failure(*, now: datetime) -> None:
    """An automatic run failed on something not foreseen: kept for admin, never shown
    as more than the fixed message."""
    machine = Machine.objects.first()
    name = "?" if machine is None else machine.name
    set_problem(name, ProblemKind.UNEXPECTED, sequence=None, now=now)
