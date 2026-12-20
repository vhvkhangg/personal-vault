"""This machine's sync status for admin and the command (docs/modules/sync.md → Slices
2-4): names, numbers, times, counts and fixed messages only, never a record value; and
the conflict queue, whose records are shown in PRIVATE mode only (admin)."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db.models import Count, F, Field, ForeignKey, Model, Q, QuerySet
from django.utils import timezone
from django.utils.text import capfirst
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters
from apps.sync.models import (
    ASKABLE,
    BackupProblem,
    Conflict,
    ConflictKind,
    GiveUp,
    Machine,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
)
from apps.sync.records import current_record as _current_record
from apps.sync.records import entry_link
from apps.sync.records import record_rev as _record_rev
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.clock import local_text
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class OtherMachine:
    name: str
    received: int
    waiting: int  # received, not applied yet (slice 4 applies them)
    given_up: int


@dataclass(frozen=True)
class Problem:
    machine: str
    message: str
    seen_at: datetime
    ask_sequence: int | None = None


def pending_entry_hide(entry_id: UUID, *, mode: PrivacyMode) -> bool | None:
    """NSFW flag of a verified pending hide, restricted to PRIVATE writes."""
    if mode is not PrivacyMode.PRIVATE:
        return None
    key = str(entry_id)
    rows = ReceivedBundle.objects.filter(applied_at__isnull=True, pending_hides__has_key=key)
    flags = [hides[key] for hides in rows.values_list("pending_hides", flat=True)]
    return any(flags) if flags else None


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
    open_conflicts: int = 0
    last_backup_at: datetime | None = None
    last_backup_name: str = ""
    backup_problem: str = ""
    backup_problem_at: datetime | None = None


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
    ProblemKind.CANNOT_APPLY: (
        "gói số {sequence} chưa áp dụng được (đang chờ dữ liệu cần thiết, không thấy file"
        " hoặc app không nhận nội dung)"
    ),
    ProblemKind.UNEXPECTED: "lần đồng bộ gặp lỗi không lường trước; thử lại bằng nút",
}


def _message(problem: SyncProblem) -> str:
    return PROBLEM_MESSAGES[ProblemKind(problem.kind)].format(sequence=problem.sequence)


def _has_passphrase() -> bool:
    return adapters.keys.get() is not None


def _others(own: str) -> list[OtherMachine]:
    rows = (
        ReceivedBundle.objects.exclude(machine=own)
        .values("machine")
        .annotate(
            received=Count("id", filter=Q(given_up_at__isnull=True)),
            waiting=Count("id", filter=Q(applied_at__isnull=True)),
            given_up=Count("id", filter=Q(given_up_at__isnull=False)),
        )
        .order_by("machine")
    )
    return [OtherMachine(r["machine"], r["received"], r["waiting"], r["given_up"]) for r in rows]


def _problems(own: str) -> list[Problem]:
    open_requests = {
        row.machine: row
        for row in GiveUp.objects.filter(before_sequence__isnull=True, asked_at__isnull=False)
    }
    problems = []
    for row in SyncProblem.objects.order_by("machine"):
        ask_sequence = row.sequence if row.machine != own and row.kind in ASKABLE else None
        message = _message(row)
        request = open_requests.get(row.machine)
        if ask_sequence is not None and request is not None:
            message = (
                f"đã nhờ {row.machine} gửi lại từ gói {request.from_sequence}; "
                f"chờ {row.machine} đồng bộ"
            )
        problems.append(Problem(row.machine, message, row.seen_at, ask_sequence))
    declaration = open_requests.get(own)
    if declaration is not None and declaration.asked_at is not None:
        problems.append(
            Problem(
                own,
                f"Máy kia nhờ gửi lại từ gói {declaration.from_sequence}: gửi ở lần đồng bộ tới",
                declaration.asked_at,
            )
        )
    return problems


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
        others=_others(machine.name),
        problems=_problems(machine.name),
        open_conflicts=Conflict.objects.filter(closed_at__isnull=True).count(),
        last_backup_at=machine.last_backup_at,
        last_backup_name=machine.last_backup_name,
        backup_problem=(
            BackupProblem(machine.backup_problem).label if machine.backup_problem else ""
        ),
        backup_problem_at=machine.backup_problem_at,
    )


# --- the conflict queue (slice 4) ------------------------------------------------------


@dataclass(frozen=True)
class ConflictRow:
    field: str
    here: str
    there: str
    differs: bool


@dataclass(frozen=True)
class ConflictDetail:
    conflict: Conflict
    kind: str
    rows: list[ConflictRow]
    # What the resolve form sends back (slice 5): the record's rev here (None: absent)
    # and the incoming rev; and which choice deletes the record on both machines.
    here_rev: UUID | None
    there_rev: UUID
    keep_deletes: bool
    take_deletes: bool


def get_conflict(conflict_id: UUID, *, mode: PrivacyMode) -> Conflict | None:
    """One conflict, in PRIVATE mode only (it holds the other machine's record)."""
    return list_conflicts(mode=mode).filter(pk=conflict_id).first()


def list_conflicts(*, mode: PrivacyMode) -> QuerySet[Conflict]:
    """Every conflict, open ones first; nothing in PUBLIC mode (not even how many)."""
    if mode is not PrivacyMode.PRIVATE:
        return Conflict.objects.none()
    return Conflict.objects.order_by(F("closed_at").desc(nulls_first=True), "detected_at")


@sensitive_variables()
def _foreign_name(column: ForeignKey[Any, Any], value: object, *, mode: PrivacyMode) -> str:
    target = column.related_model
    if isinstance(target, type) and issubclass(target, Entry):
        try:
            entry_id = UUID(str(value))
        except ValueError:
            return str(value)
        return vault.dedup_primary_names([entry_id], mode=mode).get(entry_id, "(chưa có ở máy này)")
    if (
        isinstance(target, type)
        and issubclass(target, Model)
        and any(field.name == "name" for field in target._meta.concrete_fields)
    ):
        with suppress(ValidationError):  # a held record may outlive an older schema
            name = target._default_manager.filter(pk=value).values_list("name", flat=True).first()
            if name is not None:
                return str(name)
    return str(value)


@sensitive_variables()
def _text(column: Field[Any, Any], value: object, *, mode: PrivacyMode) -> str:
    """A value as text, the same whether it came from this database or a bundle."""
    if value is None or value == "":
        return "—"
    if column.choices:
        return str(dict(column.flatchoices).get(value, value))
    if isinstance(value, bool):
        return "Có" if value else "Không"
    if isinstance(value, datetime):
        return local_text(value, zone=timezone.get_current_timezone())
    if isinstance(column, ForeignKey):
        return _foreign_name(column, value, mode=mode)
    return str(value)


@dataclass(frozen=True)
class _ShownValue:
    text: str
    # Equal display names or minute-level dates can still identify different values.
    identity: str | tuple[tuple[str, ...], ...]


@sensitive_variables()
def _shown_value(column: Field[Any, Any], value: object, *, mode: PrivacyMode) -> _ShownValue:
    with suppress(ValidationError):  # shown as it came
        value = column.to_python(value)
    identity = value.astimezone(UTC).isoformat() if isinstance(value, datetime) else str(value)
    return _ShownValue(_text(column, value, mode=mode), identity)


@sensitive_variables()
def _row_fields(
    label: str, row: dict[str, Any], *, mode: PrivacyMode, child: bool = False
) -> dict[tuple[str, str], _ShownValue]:
    model = django_apps.get_model(label)
    owner = entry_link(model) if child else None
    return {
        (capfirst(str(column.verbose_name)), f"{label}.{column.attname}"): _shown_value(
            column, row[column.attname], mode=mode
        )
        for column in model._meta.local_concrete_fields
        if column.attname in row
        and not column.primary_key
        and column.attname != owner
        and column.name not in {"rev", "kind", "normalized", "sha256", "key"}
    }


@sensitive_variables()
def _flat(
    record: dict[str, Any] | None, *, mode: PrivacyMode
) -> dict[tuple[str, str], _ShownValue]:
    """A record as field → text: an entry's own and module fields, then one line per
    kind of child row."""
    if record is None:
        return {}
    if "entry" not in record:
        return _row_fields(record["model"], record["row"], mode=mode)
    flat = _row_fields("vault.entry", record["entry"], mode=mode)
    if record["module"] is not None:
        flat |= _row_fields(record["module"]["model"], record["module"]["row"], mode=mode)
    for label, rows in sorted(record["children"].items()):
        child_fields = [_row_fields(label, row, mode=mode, child=True) for row in rows]
        lines = sorted(
            " · ".join(f"{key[0]}: {value.text}" for key, value in fields.items())
            for fields in child_fields
        )
        identity = tuple(
            sorted(
                tuple(str(value.identity) for value in fields.values()) for fields in child_fields
            )
        )
        group = capfirst(str(django_apps.get_model(label)._meta.verbose_name_plural))
        flat[group, label] = _ShownValue(" | ".join(lines), identity)
    return flat


@sensitive_variables()
def conflict_detail(conflict_id: UUID, *, mode: PrivacyMode) -> ConflictDetail | None:
    """Both versions field by field: this machine's now, and the other machine's; and
    what the resolve form needs."""
    conflict = get_conflict(conflict_id, mode=mode)
    if conflict is None:
        return None
    here_record = _current_record(conflict.entity, conflict.entity_id)
    incoming = conflict.incoming_item()
    here, there = _flat(here_record, mode=mode), _flat(incoming["record"], mode=mode)
    absent = _ShownValue("—", "")
    rows = [
        ConflictRow(
            key[0],
            here.get(key, absent).text,
            there.get(key, absent).text,
            here.get(key) != there.get(key),
        )
        for key in sorted(set(here) | set(there))
    ]
    return ConflictDetail(
        conflict, ConflictKind(conflict.kind).label, rows,
        here_rev=_record_rev(here_record), there_rev=UUID(incoming["rev"]),
        keep_deletes=here_record is None and incoming["record"] is not None,
        take_deletes=here_record is not None and incoming["record"] is None,
    )  # fmt: skip
