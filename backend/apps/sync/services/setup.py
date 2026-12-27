"""Turning sync on, naming this machine and changing its folder (docs/modules/sync.md → The
key (S5a), Turning on from the page (S5b))."""

from __future__ import annotations

import re
import stat
import uuid
from datetime import datetime
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync import keys as sync_keys
from apps.sync.models import (
    MACHINE_NAME_PATTERN,
    BackupProblem,
    Machine,
    ProblemKind,
    SyncProblem,
)
from apps.sync.services.folder import (
    SetupError,
    check_folder,
    is_bound_to_folder,
    is_settled,
    propose_name,
)
from apps.sync.services.lock import changing_folder
from apps.sync.services.lost import last_received_sequence
from apps.sync.services.secrets import (
    KeyStoreUnreadable,
    NotSetUp,
    SyncError,
    SyncFolderFailed,
    folder_errors,
    read_key_sources,
    store_ring,
)
from apps.sync.services.transfer import (
    IdentityCheckStatus,
    NoSyncFolder,
    OtherMachinePassphrase,
    SameMachineName,
    base_dir,
    check_folder_passphrase,
    highest_own_in,
    holds_machine,
    used_machine_names,
)
from apps.vault import selectors as vault_selectors
from apps.vault.services import SyncOperation
from shared.privacy import PrivacyMode
from shared.sync_folder import same_folder

MACHINE_NAME = re.compile(MACHINE_NAME_PATTERN)
_PICTURE = "media.media"


class InvalidMachineName(SetupError):
    public_message = (
        "Tên máy dài 1\u201320 ký tự, chỉ gồm a-z, 0-9 và dấu -, bắt đầu bằng chữ hoặc số (ví dụ: "
        "desktop, laptop)."
    )


class MachineNameLocked(SetupError):
    """The folder holds files under this name: a new one would look like a third machine and
    hide this machine's backups."""

    public_message = "Tên máy này đã nằm trong thư mục đồng bộ nên không đổi được nữa."


class AlreadyTurnedOn(SetupError):
    """A page left open must not change the folder behind the owner's back."""

    public_message = "Máy này đã bật đồng bộ rồi. Muốn dùng thư mục khác thì bấm “Đổi thư mục”."


class NameTaken(SetupError):
    public_message = "Tên này đã có trong thư mục đồng bộ. Đặt tên khác, ví dụ laptop-7f3a9c."

    def __init__(self, name: str) -> None:
        self.public_message = (
            f"Tên “{name}” đã có trong thư mục đồng bộ. Đặt tên khác, ví dụ laptop-7f3a9c."
        )
        super().__init__(self.public_message)


class KeyNotFoundYet(SetupError):
    public_message = (
        "Thư mục đồng bộ đã có dữ liệu nhưng chưa thấy chìa khóa. Google Drive đang tải "
        "thì đợi một lát rồi bấm lại; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia "
        "vào thư mục này."
    )


class FolderUnreadable(SetupError):
    public_message = (
        "Không đọc được thư mục đồng bộ. Đợi Google Drive tải xong rồi bấm lại; chưa lưu gì."
    )

    def __init__(self, *, machine: str | None = None) -> None:
        if machine is not None:
            self.public_message = (
                f"Chưa đọc được file của máy “{machine}” trong thư mục đồng bộ. "
                "Đợi Google Drive tải xong rồi bấm lại; chưa lưu gì."
            )
        super().__init__(self.public_message)


class FolderNotSaved(SetupError):
    public_message = (
        "Không lưu được thư mục đã chọn trên máy này. Kiểm tra ổ đĩa còn chỗ trống rồi bấm lại."
    )


class NotThisMachineFolder(SetupError):
    """The folder in use already knows this machine: in another one its bundle numbers would
    start a second story and its backups would be missing."""

    public_message = (
        "Thư mục này không có dữ liệu đồng bộ của máy này. Chọn đúng thư mục Google Drive đang "
        "dùng; muốn chuyển chỗ thì chép cả thư mục đang dùng sang đó rồi chọn lại."
    )


class PicturesInOldFolder(SetupError):
    """The only copy of a picture added here lies in the folder in use."""

    public_message = (
        "Ảnh của máy này đang nằm trong thư mục hiện tại. Bấm “Đồng bộ ngay” trước, rồi chép "
        "cả thư mục sang chỗ mới và chọn lại."
    )


class StaleFolderCopy(SetupError):
    """The copy does not hold this machine's newest bundle from the folder in use."""

    public_message = (
        "Bản chép này cũ hơn thư mục đang dùng: thiếu lần đồng bộ mới nhất của máy này. "
        "Chép lại cả thư mục sang chỗ mới rồi chọn lại."
    )


# --- the name --------------------------------------------------------------------------------


def _typed_name(raw: str) -> str:
    return raw.strip().lower()


def check_machine_name(name: str) -> str:
    if not MACHINE_NAME.fullmatch(name):
        raise InvalidMachineName
    machine = Machine.objects.first()
    if machine is not None and machine.name != name and is_settled(machine):
        raise MachineNameLocked
    return name


def can_rename() -> bool:
    """Whether to offer another name; not while the folder cannot tell. It may open this
    machine's file in the folder."""
    machine = Machine.objects.first()
    try:
        return machine is not None and not is_settled(machine)
    except SyncError:
        return False


def _claimed_in_use() -> set[str]:
    """The names already used in the folder in use; none when no folder was chosen."""
    try:
        base = base_dir()
    except NoSyncFolder:
        return set()
    with folder_errors():
        return used_machine_names(base)


def _clear_backup_problems(machine: Machine, *problems: BackupProblem) -> None:
    Machine.objects.filter(pk=machine.pk, backup_problem__in=problems).update(
        backup_problem="", backup_problem_at=None
    )


def set_machine_name(name: str) -> Machine:
    """One row, and no transaction: the checks read Drive and open a sealed file, seconds in
    which nothing else could write. The page calls it under the change lock."""
    check_machine_name(name)
    machine = Machine.objects.first()
    if machine is not None and machine.name == name:
        return machine
    if name in _claimed_in_use():
        raise NameTaken(name)
    if machine is None:
        return Machine.objects.create(name=name)
    old_name = machine.name
    with transaction.atomic():
        machine.name = name
        machine.save(update_fields=["name"])
        deleted, _ = SyncProblem.objects.filter(
            machine=old_name, kind=ProblemKind.SAME_NAME
        ).delete()
        if deleted:
            _clear_backup_problems(machine, BackupProblem.FOLDER)
    return machine


def rename_machine(typed: str) -> Machine:
    """What the page's "Đổi tên" does: the name as typed at turning on, or a proposed one
    when empty. Never beside a sync, which would send its first bundle under the old name."""
    with changing_folder():
        machine = Machine.objects.first()
        if machine is None:
            raise NotSetUp
        name = _typed_name(typed)
        if not name:
            others = _claimed_in_use() - {machine.name}
            name = propose_name(machine.machine_id, claimed=others)
        return set_machine_name(name)


# --- the folder ------------------------------------------------------------------------------


def turn_on(*, folder: Path | None = None, name: str | None = None, now: datetime) -> Machine:
    """Turn sync on in `folder` (by default the one in use, else the first one found): reuse or
    generate a key, verify the identities in the folder, then save. A machine already set up
    keeps its name and its folder; without a kept folder (a database brought to a new
    computer) the given one goes through the rules of `change_folder`."""
    with changing_folder():
        base = _default_folder() if folder is None else folder
        check_folder(base)
        _refuse_another_folder(base)
        return _use_folder(base, name=_typed_name(name or "") or None, now=now)


def change_folder(*, folder: Path, now: datetime) -> Machine:
    """Go on in another folder; nothing is copied or removed."""
    with changing_folder():
        machine = Machine.objects.first()
        if machine is None:
            raise NotSetUp
        check_folder(folder)
        if _is_in_use(folder):
            return machine
        return _use_folder(folder, name=None, now=now)


def _default_folder() -> Path:
    with folder_errors():
        base = adapters.sync_base_dir()
    if base is not None:
        return base
    found = adapters.drive_finder.candidates()
    if not found:
        raise NoSyncFolder
    return found[0]


def _refuse_another_folder(folder: Path) -> None:
    """Turning on again only finishes a turning on; the kept folder may be gone."""
    if not Machine.objects.exists():
        return
    with folder_errors():
        chosen = adapters.chosen_base_dir()
    if chosen is not None and not same_folder(chosen, folder):
        raise AlreadyTurnedOn


def _is_in_use(folder: Path) -> bool:
    """Whether `folder` is the one in use and still there; a fixed one always is."""
    if settings.SYNC_DIR is not None:
        return True
    with folder_errors():
        chosen = adapters.chosen_base_dir()
    return chosen is not None and same_folder(chosen, folder) and chosen.is_dir()


@sensitive_variables()
def _use_folder(base: Path, *, name: str | None, now: datetime) -> Machine:
    """Every check first, then: the folder and a new key's file, the kept choice, the machine,
    the ring. A stop half-way is finished by pressing again: the key is taken from its file."""
    existing = Machine.objects.first()
    if existing is None and name is not None:
        check_machine_name(name)
    sources = read_key_sources(base)
    if not sources.folder_readable:
        raise FolderUnreadable
    folder = adapters.SyncFolder(base / adapters.FOLDER_NAME)
    used: set[str] = set()
    if existing is None:
        try:
            used = used_machine_names(base)
        except OSError:
            raise FolderUnreadable from None
        if name in used:
            raise NameTaken(name)

    file_key_set = set(sources.file_keys)
    keys = sources.to_keys()
    if keys is None and sources.stored is None:
        raise KeyStoreUnreadable
    ring = "" if keys is None else keys.ring
    is_changing_folder = existing is not None and not _is_in_use(base)
    if existing is not None and is_changing_folder:
        _check_move(existing, folder, secret=ring)

    new_key: str | None = None
    if keys is not None:
        check = check_folder_passphrase(ring, folder=folder)
        if check.status is IdentityCheckStatus.CANNOT_OPEN:
            raise OtherMachinePassphrase
        if check.status is IdentityCheckStatus.UNREADABLE:
            raise FolderUnreadable(machine=check.machine)
    else:
        try:
            has_data = adapters.has_sync_data(base)
        except OSError:
            raise FolderUnreadable from None
        if has_data:
            raise KeyNotFoundYet
        new_key = sync_keys.make_key(now)

    # Every check passed. The only place that may make the folder (its last part only).
    try:
        base.mkdir(exist_ok=True)
        if new_key is not None:
            adapters.write_key_file(base, new_key)
            file_key_set.add(new_key)
    except OSError:
        raise SyncFolderFailed from None
    try:
        adapters.keep_base_dir(base)
    except OSError:
        raise FolderNotSaved from None

    with transaction.atomic():
        machine = Machine.objects.first()
        if machine is None:
            machine_id = uuid.uuid4()
            chosen = name if name is not None else propose_name(machine_id, claimed=used)
            machine = Machine.objects.create(name=chosen, machine_id=machine_id)
        if is_changing_folder:
            SyncProblem.objects.all().delete()
            _clear_backup_problems(machine, BackupProblem.FOLDER, BackupProblem.KEYS)

    store_ring(sources, file_key_set)
    return machine


def _has_own_bundles(machine: Machine) -> bool:
    return machine.sequence > 0 or last_received_sequence(machine.name) > 0


@sensitive_variables()
def _check_move(machine: Machine, folder: adapters.SyncFolder, *, secret: str) -> None:
    """Whether a machine already set up may go on in `folder`, which it does not use now."""
    has_own = _has_own_bundles(machine)
    old_highest = _old_highest_own(machine.name, require_sync_dir=has_own)
    # Settled or not: a copy made before a picture is delivered lacks that picture.
    if old_highest is not None and _has_undelivered_picture(delivered_through=old_highest):
        raise PicturesInOldFolder
    if is_bound_to_folder(machine):
        _check_own_folder(folder, machine.name, machine.machine_id, secret=secret)
    if old_highest and has_own:
        try:
            new_highest = highest_own_in(folder, machine.name)
        except OSError:
            raise FolderUnreadable from None
        if old_highest > new_highest:
            raise StaleFolderCopy


@sensitive_variables()
def _check_own_folder(
    folder: adapters.SyncFolder, name: str, machine_id: UUID, *, secret: str
) -> None:
    try:
        ours = holds_machine(folder, name, machine_id, secret=secret)
    except OSError:
        raise FolderUnreadable(machine=name) from None
    except SameMachineName:  # another machine's id under this name
        ours = False
    if not ours:
        raise NotThisMachineFolder


def _has_undelivered_picture(*, delivered_through: int) -> bool:
    changes = vault_selectors.list_changes(mode=PrivacyMode.PRIVATE).filter(
        Q(sent_at__isnull=True) | Q(bundle__gt=delivered_through),
        entity=_PICTURE,
    )
    return changes.exclude(operation=SyncOperation.TOMBSTONE).exists()


def _old_highest_own(machine: str, *, require_sync_dir: bool) -> int | None:
    """Highest bundle of `machine` in the folder in use, or None when that folder is not
    chosen, gone or unreadable. For a machine with own bundles, a missing `PV-Sync` subfolder
    counts as gone (the owner moved the sync subfolders out of the parent)."""
    try:
        folder = adapters.sync_folder()
        if folder is None:
            return None
        if require_sync_dir and not stat.S_ISDIR(folder.path.stat().st_mode):
            return None
        return highest_own_in(folder, machine)
    except OSError:
        return None
