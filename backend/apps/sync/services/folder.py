"""Which folder may hold the sync data, and what the page says about each one it offers
(docs/modules/sync.md → Turning on from the page (S5b)). Writes nothing."""

from __future__ import annotations

import stat
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.errors import MachineBusy
from apps.sync.models import Machine
from apps.sync.services.lost import last_received_sequence
from apps.sync.services.secrets import (
    SyncError,
    SyncFolderFailed,
    folder_errors,
    read_key_sources,
)
from apps.sync.services.transfer import (
    NoSyncFolder,
    SameMachineName,
    claimed_machine_names,
    holds_machine,
    require_folder,
)
from shared.sync_folder import parse_full_path, same_folder


class SetupError(Exception):
    public_message = "Thiết lập đồng bộ không thành công."


class EmptyFolderPath(SetupError):
    public_message = "Dán đường dẫn thư mục vào ô."


class NotFullPath(SetupError):
    public_message = (
        "Đường dẫn phải đầy đủ, bắt đầu bằng ổ đĩa. Ví dụ: G:\\My Drive\\PersonalVault."
    )


class FolderNotFound(SetupError):
    public_message = (
        "Không thấy thư mục này, cả thư mục chứa nó cũng không có. Kiểm tra lại đường dẫn."
    )


class FolderIsFile(SetupError):
    public_message = "Đường dẫn này là một file, không phải thư mục."


class FolderHoldsData(SetupError):
    public_message = (
        "Thư mục đồng bộ và thư mục dữ liệu của app không được trùng hay nằm trong nhau, vì dữ "
        "liệu chưa khóa sẽ lên Google Drive. Chọn thư mục khác."
    )


class FolderInVault(SetupError):
    public_message = (
        "Không dùng thư mục trong vault Obsidian: app chỉ đọc vault, không ghi vào đó. Chọn thư "
        "mục khác."
    )


class FolderOutsideStandIn(SetupError):
    public_message = "Bản chạy thử chỉ dùng được thư mục Google Drive giả của nó."


class FixedFolder(SetupError):
    public_message = "Bản chạy thử dùng thư mục cố định, không đổi được."


def accepted_folder(raw: str) -> Path:
    """The folder a pasted path names, or the refusal that says what to correct."""
    text = raw.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()  # Explorer's "Copy as path" adds quotes
    if not text:
        raise EmptyFolderPath
    path = Path(text)
    check_folder(path)
    return path


def check_folder(path: Path) -> None:
    """Refuse a folder that must not hold the sync data. Every way in passes here."""
    if parse_full_path(str(path)) is None:
        raise NotFullPath
    if settings.SYNC_DIR is not None:
        if not same_folder(path, Path(settings.SYNC_DIR)):
            raise FixedFolder
        return
    _check_place(path)
    match adapters.forbidden_place(path):
        case adapters.ForbiddenPlace.DATA:
            raise FolderHoldsData
        case adapters.ForbiddenPlace.VAULT:
            raise FolderInVault
        case adapters.ForbiddenPlace.OUTSIDE_STAND_IN:
            raise FolderOutsideStandIn


_INVALID_NAME = 123  # Windows: a character no file name may hold, such as "|"


def _check_place(path: Path) -> None:
    """A folder, or a new one inside a folder: only the last part is ever made. One that
    cannot be read for a moment passes: the preview and the button's own reading say so."""
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        if not path.parent.is_dir():
            raise FolderNotFound from None
    except OSError as error:
        if getattr(error, "winerror", None) == _INVALID_NAME:
            raise FolderNotFound from None
    else:
        if not stat.S_ISDIR(mode):
            raise FolderIsFile


@sensitive_variables()
def is_settled(machine: Machine) -> bool:
    """Whether the folder in use already knows this machine, so its name stays and only a
    folder with its identity file may follow: it sent a bundle, received one of its own back
    (a restored database counts from before), or left its identity file, as a backup does.
    Another machine's file under the same name does not count: renaming is the way out.

    A `SyncError` when no number says so and the folder cannot tell."""
    if machine.sequence > 0 or last_received_sequence(machine.name) > 0:
        return True
    try:
        folder = require_folder()
    except NoSyncFolder:
        return False
    with folder_errors():
        if machine.name not in claimed_machine_names(folder):
            return False  # without opening anything: that takes about a second
        sources = read_key_sources()
        if not sources.folder_readable:
            raise SyncFolderFailed
        keys = sources.to_keys()
        ring = "" if keys is None else keys.ring
        try:
            return holds_machine(folder, machine.name, machine.machine_id, secret=ring)
        except SameMachineName:
            return False


def is_bound_to_folder(machine: Machine) -> bool:
    """`is_settled` for choosing another folder, where "not known" counts as no: the owner must
    be able to leave a folder that is gone. `MachineBusy` surfaces: that folder is there, and a
    "no" would skip the check that the new one is this machine's."""
    try:
        return is_settled(machine)
    except MachineBusy:
        raise
    except SyncError:
        return False


def propose_name(machine_id: UUID, *, claimed: Collection[str]) -> str:
    prefix = "laptop" if adapters.power.has_battery() else "desktop"
    hex_id = machine_id.hex
    for width in (6, 8):
        candidate = f"{prefix}-{hex_id[:width]}"
        if candidate not in claimed:
            return candidate
    return f"{prefix}-{hex_id[:10]}"


@dataclass(frozen=True)
class FolderChoice:
    path: Path
    text: str  # what will happen there


@dataclass(frozen=True)
class FolderChoices:
    folders: list[FolderChoice]  # the first one is the proposal
    proposed_name: str


def folder_choices(*, extra: Path | None = None) -> FolderChoices:
    """The folders to offer, `extra` (one the owner asked to look at) first."""
    machine = Machine.objects.first()
    try:
        is_bound = machine is not None and is_bound_to_folder(machine)
    except MachineBusy:
        is_bound = True  # the careful text; this page also shows the refusal, so it must open
    taken: set[str] = set()
    folders = []
    for path in _offered(extra):
        try:
            claimed = claimed_machine_names(adapters.SyncFolder(path / adapters.FOLDER_NAME))
            text = _preview(path, claimed=claimed, machine=machine, is_bound=is_bound)
        except OSError:
            text = "Chưa đọc được thư mục này. Đợi Google Drive tải xong rồi bấm “Tìm lại”."
        else:
            taken |= claimed
        folders.append(FolderChoice(path, text))
    return FolderChoices(folders, proposed_name=propose_name(uuid.uuid4(), claimed=taken))


def _offered(extra: Path | None) -> list[Path]:
    if settings.SYNC_DIR is not None:
        return [Path(settings.SYNC_DIR)]
    offered: list[Path] = []
    for path in (extra, _kept_folder(), *adapters.drive_finder.candidates()):
        if path is not None and not any(same_folder(path, other) for other in offered):
            offered.append(path)
    return offered


def _kept_folder() -> Path | None:
    """The folder in use, unless it is gone or not known: offering it again would make it anew
    in a place Drive has left. The page's status line says what is wrong with it."""
    try:
        return adapters.sync_base_dir()
    except OSError:
        return None


def _preview(path: Path, *, claimed: set[str], machine: Machine | None, is_bound: bool) -> str:
    if machine is not None:
        if machine.name in claimed:
            return "Có dữ liệu đồng bộ của máy này."
        if is_bound:
            return "Không có dữ liệu đồng bộ của máy này."
    if claimed:
        names = ", ".join(f"“{name}”" for name in sorted(claimed))
        others = "máy" if len(claimed) == 1 else "các máy"
        return f"Máy này sẽ nối với {others} {names} đã có trong thư mục."
    if adapters.has_sync_data(path):
        return "Thư mục đã có dữ liệu đồng bộ: máy này sẽ dùng chung."
    return "Đây là máy đầu tiên: app sẽ tạo thư mục và chìa khóa."
