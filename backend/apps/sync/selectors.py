"""This machine's sync status for admin and the command (docs/modules/sync.md → Slices 2
and 3): names, numbers, times, counts and fixed messages only, never a record value."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime

from django.db.models import Count, Q

from apps.sync import adapters
from apps.sync.models import Machine, ProblemKind, ReceivedBundle, SyncProblem
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class OtherMachine:
    name: str
    received: int
    waiting: int  # received, not applied yet (slice 4 applies them)


@dataclass(frozen=True)
class Problem:
    machine: str
    message: str
    seen_at: datetime


@dataclass(frozen=True)
class MachineStatus:
    name: str | None
    passphrase_set: bool
    folder_set: bool
    waiting: int  # changes not sent yet
    sequence: int = 0  # the last bundle this machine wrote
    last_push_at: datetime | None = None
    others: list[OtherMachine] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


# The fixed text admin and the command show for each problem: a number at most, never a
# record value.
PROBLEM_MESSAGES = {
    ProblemKind.GAP: "đang chờ gói số {sequence} (Drive có thể chưa tải xong)",
    ProblemKind.UNREADABLE: "gói số {sequence} không mở được (file hỏng hoặc chưa tải xong)",
    ProblemKind.UNKNOWN_FORMAT: "gói số {sequence} không phải gói đồng bộ app này biết",
    ProblemKind.OTHER_PASSPHRASE: (
        "không mở được file nhận diện của máy đó: passphrase khác (nhập lại bằng"
        " sync_setup --passphrase-only), hoặc Drive chưa tải xong"
    ),
    ProblemKind.NEWER_APP: "gói số {sequence} do bản app mới hơn tạo: cập nhật app máy này",
    ProblemKind.SAME_NAME: "một máy khác cũng dùng tên này; đặt tên khác bằng sync_setup",
    ProblemKind.OWN_PASSPHRASE: (
        "file nhận diện của máy này không mở được bằng passphrase hiện tại: nhập lại"
        " passphrase cũ bằng sync_setup --passphrase-only"
    ),
    ProblemKind.FOLDER: "không đọc hoặc ghi được thư mục đồng bộ",
}


def _message(problem: SyncProblem) -> str:
    return PROBLEM_MESSAGES[ProblemKind(problem.kind)].format(sequence=problem.sequence)


def _has_passphrase() -> bool:
    return adapters.keys.get() is not None


def _others() -> list[OtherMachine]:
    rows = (
        ReceivedBundle.objects.values("machine")
        .annotate(received=Count("id"), waiting=Count("id", filter=Q(applied_at__isnull=True)))
        .order_by("machine")
    )
    return [OtherMachine(r["machine"], r["received"], r["waiting"]) for r in rows]


def _problems() -> list[Problem]:
    return [
        Problem(p.machine, _message(p), p.seen_at) for p in SyncProblem.objects.order_by("machine")
    ]


def machine_status(*, mode: PrivacyMode) -> MachineStatus:
    """What sync has done is shown in PRIVATE mode only, like the outbox it reports on."""
    machine = Machine.objects.first()
    status = MachineStatus(
        name=None if machine is None else machine.name,
        passphrase_set=_has_passphrase(),
        folder_set=adapters.sync_folder() is not None,
        waiting=vault.list_changes(mode=mode).filter(sent_at__isnull=True).count(),
    )
    if mode is not PrivacyMode.PRIVATE or machine is None:
        return status
    return replace(
        status,
        sequence=machine.sequence,
        last_push_at=machine.last_push_at,
        others=_others(),
        problems=_problems(),
    )
