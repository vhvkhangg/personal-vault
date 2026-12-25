"""One status line for sync and backup (docs/modules/sync.md → One status line (S10)).

Reads only; names, times and flags only, never a record value or count. Evaluates the 17 rules
in order and stops at the first that holds so later costly checks (such as conflicts) do not run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import assert_never

from django.utils import timezone

from apps.sync import adapters, selectors, services
from apps.sync.models import (
    BackupProblem,
    GiveUp,
    Machine,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
)
from apps.sync.selectors import FolderState
from shared.privacy import PrivacyMode


class LineKind(StrEnum):
    TODO = "todo"  # rows 1-11 (yellow)
    WAIT = "wait"  # rows 12-16 (blue)
    FINE = "fine"  # row 17 (green)


class LineAction(StrEnum):
    TURN_ON = "turn_on"
    CHOOSE_FOLDER = "choose_folder"
    SYNC = "sync"
    SYNC_PAGE = "sync_page"
    CONFLICTS = "conflicts"
    PIN = "pin"


@dataclass(frozen=True)
class StatusLine:
    kind: LineKind
    text: str
    action: LineAction | None = None


class _ProblemSlot(StrEnum):
    DAMAGED_COPY = "damaged_copy"  # row 4
    SAME_NAME = "same_name"  # row 5
    MISSING_KEY = "missing_key"  # row 6
    FOLDER = "folder"  # row 7
    NEWER_APP = "newer_app"  # row 8
    FAILED = "failed"  # row 9
    BUNDLE = "bundle"  # row 12 (own) or rows 14-15 (other)


def _sync_slot(kind: ProblemKind) -> _ProblemSlot:
    """Exhaustive mapping of every `ProblemKind` to its row slot."""
    match kind:
        case ProblemKind.SAME_NAME:
            return _ProblemSlot.SAME_NAME
        case ProblemKind.OWN_PASSPHRASE | ProblemKind.OTHER_PASSPHRASE:
            return _ProblemSlot.MISSING_KEY
        case ProblemKind.FOLDER:
            return _ProblemSlot.FOLDER
        case ProblemKind.NEWER_APP:
            return _ProblemSlot.NEWER_APP
        case ProblemKind.UNEXPECTED:
            return _ProblemSlot.FAILED
        case (
            ProblemKind.GAP
            | ProblemKind.UNREADABLE
            | ProblemKind.UNKNOWN_FORMAT
            | ProblemKind.CANNOT_APPLY
        ):
            return _ProblemSlot.BUNDLE
        case _ as unreachable:
            assert_never(unreachable)


def _backup_slot(problem: BackupProblem) -> _ProblemSlot:
    """Exhaustive mapping of every `BackupProblem` to its row slot."""
    match problem:
        case BackupProblem.DAMAGED_COPY:
            return _ProblemSlot.DAMAGED_COPY
        case BackupProblem.KEYS | BackupProblem.NOT_SET_UP:
            return _ProblemSlot.MISSING_KEY
        case BackupProblem.FOLDER:
            return _ProblemSlot.FOLDER
        case BackupProblem.CHECK_FAILED | BackupProblem.UNEXPECTED:
            return _ProblemSlot.FAILED
        case _ as unreachable:
            assert_never(unreachable)


class _Context:
    """Lazy state for the checks after row 2: nothing costly runs until its row is reached."""

    def __init__(
        self,
        *,
        machine: Machine,
        mode: PrivacyMode,
        folder_state: FolderState | None,
    ) -> None:
        self.machine = machine
        self.mode = mode
        self._given_folder_state = folder_state
        self._folder_state: FolderState | None = None
        self._problems: list[tuple[str, _ProblemSlot]] | None = None
        self._conflicts: tuple[int, bool] | None = None
        self._open_requests: dict[str, GiveUp] | None = None

    @property
    def folder_state(self) -> FolderState:
        if self._folder_state is None:
            if self._given_folder_state is not None:
                self._folder_state = self._given_folder_state
            else:
                try:
                    chosen = adapters.chosen_base_dir()
                except OSError:
                    self._folder_state = FolderState.GONE
                else:
                    self._folder_state = FolderState.NONE if chosen is None else FolderState.OK
        return self._folder_state

    @property
    def backup_slot(self) -> _ProblemSlot | None:
        if not self.machine.backup_problem:
            return None
        return _backup_slot(BackupProblem(self.machine.backup_problem))

    @property
    def problems(self) -> list[tuple[str, _ProblemSlot]]:
        if self._problems is None:
            rows = SyncProblem.objects.order_by("machine").values_list("machine", "kind")
            self._problems = [(name, _sync_slot(ProblemKind(kind))) for name, kind in rows]
        return self._problems

    @property
    def conflicts(self) -> tuple[int, bool]:
        if self._conflicts is None:
            self._conflicts = selectors.open_conflicts_seen(mode=self.mode)
        return self._conflicts

    @property
    def open_requests(self) -> dict[str, GiveUp]:
        if self._open_requests is None:
            self._open_requests = selectors.open_requests(mode=self.mode)
        return self._open_requests

    def has_problem(self, slot: _ProblemSlot) -> bool:
        return self.backup_slot is slot or any(kind is slot for _, kind in self.problems)

    def peer_bundle_machines(self) -> list[str]:
        return [
            name
            for name, slot in self.problems
            if name != self.machine.name and slot is _ProblemSlot.BUNDLE
        ]


def _local(at: datetime) -> datetime:
    return timezone.localtime(at, timezone.get_default_timezone())


def _format_time(at: datetime, *, now: datetime) -> str:
    local_at, today = _local(at), _local(now).date()
    clock_text = local_at.strftime("%H:%M")
    if local_at.date() == today:
        return f"hôm nay {clock_text}"
    if local_at.date() == today - timedelta(days=1):
        return f"hôm qua {clock_text}"
    return local_at.strftime("%d/%m/%Y %H:%M")


def _disk_nearly_full() -> StatusLine | None:
    if not adapters.is_disk_nearly_full():
        return None
    return StatusLine(
        LineKind.TODO,
        "Ổ đĩa của máy này gần đầy (còn dưới 1 GB) nên app có thể không lưu được. Dọn bớt ổ đĩa.",
        None,
    )


def _sync_not_on() -> StatusLine:
    return StatusLine(
        LineKind.TODO,
        "Chưa bật đồng bộ nên chưa có bản sao lưu nào.",
        LineAction.TURN_ON,
    )


def _no_folder_chosen(ctx: _Context) -> StatusLine | None:
    if ctx.folder_state is not FolderState.NONE:
        return None
    return StatusLine(
        LineKind.TODO,
        "Máy này chưa chọn thư mục đồng bộ.",
        LineAction.CHOOSE_FOLDER,
    )


def _damaged_backup_copy(ctx: _Context) -> StatusLine | None:
    if ctx.backup_slot is not _ProblemSlot.DAMAGED_COPY:
        return None
    return StatusLine(
        LineKind.TODO,
        "File dữ liệu của app có thể bị hỏng. Bấm “Đồng bộ ngay” để thử lại; "
        "nếu vẫn vậy, bấm “Khôi phục từ bản sao lưu” ở trang Đồng bộ.",
        LineAction.SYNC,
    )


def _same_machine_name(ctx: _Context) -> StatusLine | None:
    if not ctx.has_problem(_ProblemSlot.SAME_NAME):
        return None
    return StatusLine(
        LineKind.TODO,
        "Có máy khác cũng dùng tên của máy này. Đổi tên ở trang Đồng bộ; "
        "nếu trang đó không có nút “Đổi tên”, kiểm tra xem đã chọn đúng thư mục đồng bộ chưa.",
        LineAction.SYNC_PAGE,
    )


def _missing_key(ctx: _Context) -> StatusLine | None:
    if not ctx.has_problem(_ProblemSlot.MISSING_KEY):
        return None
    return StatusLine(
        LineKind.TODO,
        "Thiếu chìa khóa đồng bộ. Mở Google Drive, đợi nó tải xong rồi bấm “Đồng bộ ngay”; "
        "nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ.",
        LineAction.SYNC,
    )


def _folder_failed(ctx: _Context) -> StatusLine | None:
    if ctx.folder_state is not FolderState.GONE and not ctx.has_problem(_ProblemSlot.FOLDER):
        return None
    return StatusLine(
        LineKind.TODO,
        "Không đọc hoặc ghi được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi bấm "
        "“Đồng bộ ngay”.",
        LineAction.SYNC,
    )


def _newer_app(ctx: _Context) -> StatusLine | None:
    if not ctx.has_problem(_ProblemSlot.NEWER_APP):
        return None
    return StatusLine(
        LineKind.TODO,
        "Có dữ liệu do bản Personal Vault mới hơn tạo. Cập nhật app trên máy này rồi mở lại.",
        None,
    )


def _other_failure(ctx: _Context) -> StatusLine | None:
    if not ctx.has_problem(_ProblemSlot.FAILED):
        return None
    return StatusLine(
        LineKind.TODO,
        "Lần đồng bộ hoặc sao lưu gần nhất gặp lỗi. Bấm “Đồng bộ ngay” để thử lại.",
        LineAction.SYNC,
    )


def _visible_conflict(ctx: _Context) -> StatusLine | None:
    if not ctx.conflicts[0]:
        return None
    return StatusLine(
        LineKind.TODO,
        "Có xung đột đang chờ bạn chọn.",
        LineAction.CONFLICTS,
    )


def _hidden_conflict(ctx: _Context) -> StatusLine | None:
    if not ctx.conflicts[1]:
        return None
    return StatusLine(
        LineKind.TODO,
        "Có xung đột cần PIN để xem.",
        LineAction.PIN,
    )


def _own_bundle_waiting(ctx: _Context) -> StatusLine | None:
    own = ctx.machine.name
    if not any(name == own and slot is _ProblemSlot.BUNDLE for name, slot in ctx.problems):
        return None
    return StatusLine(
        LineKind.WAIT,
        "Đang chờ một phần dữ liệu của máy này. Đợi Google Drive tải xong, app tự nhận tiếp.",
        None,
    )


def _waiting_to_send(ctx: _Context) -> StatusLine | None:
    if not services.has_to_send():
        return None
    return StatusLine(
        LineKind.WAIT,
        "Có thay đổi chưa gửi. App tự gửi trong khoảng 15 phút; "
        "sắp tắt máy thì bấm “Đồng bộ ngay”.",
        LineAction.SYNC,
    )


def _other_bundle_unasked(ctx: _Context) -> StatusLine | None:
    peers = ctx.peer_bundle_machines()
    if not peers:
        return None
    requests = ctx.open_requests
    for name in peers:
        if name not in requests:
            return StatusLine(
                LineKind.WAIT,
                f"Đang chờ một phần dữ liệu của máy “{name}”. Đợi Google Drive tải xong, "
                "app tự nhận tiếp; nếu đã tải xong mà vẫn vậy, nhờ máy đó gửi lại ở trang Đồng bộ.",
                LineAction.SYNC_PAGE,
            )
    return None


def _still_waiting_for_resend(name: str, request: GiveUp, *, bundle_peers: set[str]) -> bool:
    if name in bundle_peers:
        return True
    return not ReceivedBundle.objects.filter(
        machine=name, sequence__gte=request.from_sequence
    ).exists()


def _other_bundle_asked(ctx: _Context) -> StatusLine | None:
    # Row 13 already returned when any open ask has not left yet or would be sent again.
    # Holds while the peer still has a bundle problem, or nothing from `from_sequence` on
    # arrived from it (ends when the late bundle arrives after all).
    asked = [name for name in sorted(ctx.open_requests) if name != ctx.machine.name]
    if not asked:
        return None
    bundle_peers = set(ctx.peer_bundle_machines())
    for name in asked:
        if _still_waiting_for_resend(name, ctx.open_requests[name], bundle_peers=bundle_peers):
            return StatusLine(
                LineKind.WAIT,
                f"Đã nhờ máy “{name}” gửi lại. Mở Personal Vault trên máy đó và đợi nó đồng bộ.",
                None,
            )
    return None


def _no_backup_today() -> StatusLine:
    return StatusLine(
        LineKind.WAIT,
        "Hôm nay chưa sao lưu. App tự làm trong khoảng 15 phút.",
        LineAction.SYNC,
    )


def _all_fine(machine: Machine, *, last_backup_at: datetime, now: datetime) -> StatusLine:
    backup_time = _format_time(last_backup_at, now=now)
    text = f"Không có việc gì phải làm. Sao lưu gần nhất: {backup_time}."
    latest = (
        ReceivedBundle.objects.exclude(machine=machine.name)
        .filter(given_up_at__isnull=True)
        .order_by("-received_at", "machine")
        .first()
    )
    if latest is not None:
        received_time = _format_time(latest.received_at, now=now)
        text = f"{text} Nhận từ máy “{latest.machine}”: {received_time}."
    return StatusLine(LineKind.FINE, text, None)


_CHECKS: tuple[Callable[[_Context], StatusLine | None], ...] = (
    _no_folder_chosen,
    _damaged_backup_copy,
    _same_machine_name,
    _missing_key,
    _folder_failed,
    _newer_app,
    _other_failure,
    _visible_conflict,
    _hidden_conflict,
    _own_bundle_waiting,
    _waiting_to_send,
    _other_bundle_unasked,
    _other_bundle_asked,
)


def status_line(
    *,
    mode: PrivacyMode,
    now: datetime,
    folder_state: FolderState | None = None,
) -> StatusLine:
    """One sentence with the next step and its button (docs/modules/sync.md → S10)."""
    if (line := _disk_nearly_full()) is not None:
        return line
    machine = Machine.objects.first()
    if machine is None:
        return _sync_not_on()
    ctx = _Context(machine=machine, mode=mode, folder_state=folder_state)
    for check in _CHECKS:
        if (line := check(ctx)) is not None:
            return line
    last = machine.last_backup_at
    if last is None or _local(last).date() != _local(now).date():
        return _no_backup_today()
    return _all_fine(machine, last_backup_at=last, now=now)
