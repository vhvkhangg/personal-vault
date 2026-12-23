"""This machine's sync status for admin and the command (docs/modules/sync.md → Slices
2-4): names, numbers, times, counts and fixed messages only, never a record value; and
the conflict queue, where a conflict that touches an NSFW entry shows with the PIN only."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import StrEnum
from itertools import batched
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Count, F, Field, ForeignKey, Model, Q, QuerySet
from django.utils import timezone
from django.utils.text import capfirst
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, hooks
from apps.sync import keys as sync_keys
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
    new_here_digest,
    took_map,
)
from apps.sync.records import current_record as _current_record
from apps.sync.records import entry_link, rows_of
from apps.sync.records import record_rev as _record_rev
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.clock import local_text
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key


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


class FolderState(StrEnum):
    NONE = "none"  # never chosen on this computer
    OK = "ok"
    GONE = "gone"  # chosen, but gone, unreadable or in a forbidden place


@dataclass(frozen=True)
class MachineStatus:
    name: str | None
    has_unsent: bool
    waiting: int | None  # changes not sent yet; None without the PIN
    folder: str = ""  # its path; empty when none was chosen or it is not known
    folder_state: FolderState = FolderState.NONE
    folder_fixed: bool = False  # development: the folder cannot be changed
    key_text: str = ""
    sequence: int = 0  # the last bundle this machine wrote
    last_push_at: datetime | None = None
    others: list[OtherMachine] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    open_conflicts: int = 0  # those the mode may see
    hidden_conflict: bool = False  # without the PIN: another one is open
    last_backup_at: datetime | None = None
    last_backup_name: str = ""
    backup_problem: str = ""
    backup_problem_at: datetime | None = None
    notes: list[str] = field(default_factory=list)  # the lines modules add (`hooks`)


# The fixed text admin and the command show for each problem: a number at most, never a
# record value.
PROBLEM_MESSAGES = {
    ProblemKind.GAP: "đang chờ gói số {sequence} (Drive có thể chưa tải xong)",
    ProblemKind.UNREADABLE: (
        "gói số {sequence} không mở được (file hỏng, chưa tải xong hoặc thiếu chìa khóa của "
        "máy kia)"
    ),
    ProblemKind.UNKNOWN_FORMAT: "gói số {sequence} không phải gói đồng bộ app này biết",
    ProblemKind.OTHER_PASSPHRASE: (
        "chưa mở được dữ liệu của máy kia bằng các chìa khóa đang có. Google Drive đang tải "
        "thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ"
    ),
    ProblemKind.NEWER_APP: "gói số {sequence} do bản app mới hơn tạo: cập nhật app máy này",
    ProblemKind.SAME_NAME: "một máy khác cũng dùng tên này; đổi tên khác ở trang Đồng bộ",
    ProblemKind.OWN_PASSPHRASE: (
        "chưa mở được file nhận diện của máy này bằng các chìa khóa đang có. Google Drive đang "
        "tải thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục "
        "đồng bộ"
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


@sensitive_variables()
def _folder_status() -> tuple[str, FolderState, str]:
    """The folder in use, whether it can be read, and where the keys are; never a key."""
    path, state, texts = "", FolderState.NONE, list[str]()
    try:
        chosen = adapters.chosen_base_dir()
        if chosen is not None:
            path = str(chosen)
            adapters.require_kept_base(chosen)
            texts = adapters.key_file_texts(chosen)
            state = FolderState.OK
    except adapters.FolderForbidden:  # it is there, so "not found" would be wrong
        path, state = "", FolderState.GONE
    except OSError:
        state = FolderState.GONE
    # After the `try`: a key store that fails here must not carry an error with the path.
    in_files = {key for text in texts for key in sync_keys.keys_in_file(text)}
    return path, state, _key_text(in_files, readable=state is not FolderState.GONE)


@sensitive_variables()
def _key_text(in_files: set[str], *, readable: bool) -> str:
    """Where the generated keys are, compared without repairing anything; never a key."""
    ring = sync_keys.ring_lines(adapters.keys.get() or "")
    here = {key for key in ring if sync_keys.is_generated(key)}
    if here and not readable:
        return "có ở máy này; chưa đọc được thư mục đồng bộ"
    if here and here <= in_files:
        return "có ở máy này và trong thư mục đồng bộ"
    if here:
        return "có ở máy này, chưa có trong thư mục đồng bộ (app tự chép ở lần đồng bộ tới)"
    if in_files:
        return "có trong thư mục đồng bộ, chưa có ở máy này (app tự lấy ở lần đồng bộ tới)"
    return "chưa có"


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
    """What sync has done, and where. Without the PIN nothing in it counts records, for such
    a number would count NSFW ones: whether changes wait is a bare yes or no over all of
    them, and the conflicts are those the mode may see."""
    machine = Machine.objects.first()
    unsent = vault.list_changes(mode=PrivacyMode.PRIVATE).filter(sent_at__isnull=True)
    folder, folder_state, key_text = _folder_status()
    status = MachineStatus(
        name=None if machine is None else machine.name,
        has_unsent=unsent.exists(),
        waiting=unsent.count() if mode is PrivacyMode.PRIVATE else None,
        folder=folder,
        folder_state=folder_state,
        folder_fixed=settings.SYNC_DIR is not None,
        key_text=key_text,
    )
    if machine is None:
        return status
    open_conflicts, hidden_conflict = _open_conflicts_seen(mode=mode)
    return replace(
        status,
        sequence=machine.sequence,
        last_push_at=machine.last_push_at,
        others=_others(machine.name),
        problems=_problems(machine.name),
        open_conflicts=open_conflicts,
        hidden_conflict=hidden_conflict,
        last_backup_at=machine.last_backup_at,
        last_backup_name=machine.last_backup_name,
        backup_problem=(
            BackupProblem(machine.backup_problem).label if machine.backup_problem else ""
        ),
        backup_problem_at=machine.backup_problem_at,
        notes=hooks.page_notes(mode=mode),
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
    new_here_summary: str = ""
    new_here_digest: str = ""


def new_here_dependents(
    entity: str,
    entity_id: UUID,
    took: Mapping[tuple[str, UUID], Collection[UUID]],
    *,
    own_sequence: int | None,
    mode: PrivacyMode,
    dependents: Iterable[vault.Dependent] | None = None,
) -> list[vault.Dependent]:
    """Records deleting `(entity, entity_id)` would remove here that `took` does not cover;
    without the PIN only those that touch no NSFW entry."""
    candidates = (
        vault.deleted_dependents(entity, entity_id, mode=mode)
        if dependents is None
        else list(dependents)
    )
    uncovered = [
        dep for dep in candidates if dep.rev not in took.get((dep.entity, dep.entity_id), ())
    ]
    if own_sequence is None or not uncovered:
        return uncovered
    # Own bundle replay: only a record with an unsent change or one sent in a later bundle is new.
    by_entity: dict[str, list[UUID]] = {}
    for dep in uncovered:
        by_entity.setdefault(dep.entity, []).append(dep.entity_id)
    newer_outbox: set[tuple[str, UUID, UUID]] = set()
    changes = vault.list_changes(mode=mode)
    for dep_entity, ids in by_entity.items():
        for chunk in batched(ids, 500, strict=False):
            rows = (
                changes.filter(
                    Q(sent_at__isnull=True) | Q(bundle__gt=own_sequence),
                    entity=dep_entity,
                    entity_id__in=chunk,
                )
                .order_by()
                .values_list("entity_id", "rev")
            )
            for record_id, rev in rows:
                newer_outbox.add((dep_entity, record_id, rev))
    return [dep for dep in uncovered if (dep.entity, dep.entity_id, dep.rev) in newer_outbox]


@sensitive_variables()
def new_here_for_conflict(conflict: Conflict, *, mode: PrivacyMode) -> list[vault.Dependent]:
    """New-here records that deleting `conflict`'s record here now would remove. A conflict
    the mode may see has none that it hides (`_apart_from_nsfw`), so the list is whole."""
    incoming = conflict.incoming_item()
    if incoming.get("record") is not None:
        return []
    own = Machine.objects.values_list("name", flat=True).first()
    own_sequence = conflict.sequence if conflict.machine == own else None
    return new_here_dependents(
        conflict.entity,
        conflict.entity_id,
        took_map(incoming.get("took")),
        own_sequence=own_sequence,
        mode=mode,
    )


def _new_here_summary(items: list[vault.Dependent]) -> str:
    if not items:
        return ""
    counts = Counter(vault.record_label(dep.entity) for dep in items)
    ordered = sorted(counts.items(), key=lambda pair: vietnamese_sort_key(pair[0]))
    return " · ".join(f"{label}: {count}" for label, count in ordered)


def _pks_here(entity: str, ids: Collection[UUID], *, mode: PrivacyMode) -> set[UUID]:
    """Those of `ids` that are here and that the mode may name."""
    records = vault.records_apart_from_nsfw(entity, mode=mode)
    return {
        pk
        for chunk in batched(ids, 500, strict=False)
        for pk in records.filter(pk__in=chunk).order_by().values_list("pk", flat=True)
    }


@sensitive_variables()
def _has_key_of_a_hidden_one(
    conflict: Conflict, record: dict[str, Any] | None, *, mode: PrivacyMode
) -> bool:
    """Whether the version sent clashes with a record hidden here: a page about it would
    show that record's name or id, or ask the owner to mend one they cannot find."""
    own = record["module"] if record is not None and "entry" in record else record
    return own is not None and vault.has_key_of_a_hidden_record(
        own["model"], own["row"], pk=conflict.entity_id, mode=mode
    )


def _delete_touches_a_hidden_one(conflict: Conflict, *, mode: PrivacyMode) -> bool:
    """Whether deleting the record here would remove a hidden one or empty its link."""
    record = conflict.entity, conflict.entity_id
    every = vault.dependents(*record, mode=PrivacyMode.PRIVATE)
    return len(vault.dependents(*record, mode=mode)) < len(every)


def _hidden_here(entity: str, ids: Collection[UUID], *, mode: PrivacyMode) -> set[UUID]:
    return _pks_here(entity, ids, mode=PrivacyMode.PRIVATE) - _pks_here(entity, ids, mode=mode)


@sensitive_variables()
def _apart_from_nsfw(conflicts: Iterable[Conflict], *, mode: PrivacyMode) -> set[UUID]:
    """The conflicts that touch no NSFW entry, by the rule the outbox has too
    (`vault.records_apart_from_nsfw`), for this machine's record and for the incoming one.
    Hidden too: a delete that touches a hidden record, and a version that names a tag or
    group hidden here or has a hidden record's unique key. Fail closed: a record that names
    an entry unknown here, that is on neither machine any more or that this app cannot read
    is not among them."""
    readable: list[tuple[Conflict, dict[str, Any] | None, _Links]] = []
    by_entity: dict[str, set[UUID]] = {}
    named: _Links = {}
    for conflict in conflicts:
        with suppress(LookupError, TypeError, ValueError, ValidationError):
            vault.records_apart_from_nsfw(conflict.entity, mode=mode)  # a kind this app knows
            record = conflict.incoming_item()["record"]
            links = _links(record)
            if _has_key_of_a_hidden_one(conflict, record, mode=mode):
                continue
            readable.append((conflict, record, links))
            by_entity.setdefault(conflict.entity, set()).add(conflict.entity_id)
            for entity, ids in links.items():
                named.setdefault(entity, set()).update(ids)
    allowed: set[UUID] = set()  # entries here without the mark, in the trash or not
    for chunk in batched(named.pop(vault.ENTRY_ENTITY, set()), 500, strict=False):
        allowed.update(vault.dedup_primary_names(chunk, mode=mode))
    hidden = {entity: _hidden_here(entity, ids, mode=mode) for entity, ids in named.items()}
    here = {key: _pks_here(key, ids, mode=PrivacyMode.PRIVATE) for key, ids in by_entity.items()}
    apart = {key: _pks_here(key, ids, mode=mode) for key, ids in by_entity.items()}

    shown: set[UUID] = set()
    for conflict, record, links in readable:
        entity, is_here = conflict.entity, conflict.entity_id in here[conflict.entity]
        if is_here and conflict.entity_id not in apart[entity]:
            continue
        if record is None:
            if not is_here or _delete_touches_a_hidden_one(conflict, mode=mode):
                continue
        elif (
            ("entry" in record and record["entry"].get("nsfw") is not False)
            or not links.get(vault.ENTRY_ENTITY, set()) <= allowed
            or any(ids & hidden.get(kind, set()) for kind, ids in links.items())
        ):
            continue
        shown.add(conflict.pk)
    return shown


def _shown_conflicts(conflicts: QuerySet[Conflict], *, mode: PrivacyMode) -> QuerySet[Conflict]:
    if mode is PrivacyMode.PRIVATE:
        return conflicts
    return conflicts.filter(pk__in=_apart_from_nsfw(conflicts, mode=mode))


def get_conflict(conflict_id: UUID, *, mode: PrivacyMode) -> Conflict | None:
    """One conflict the mode may see; hidden and unknown look alike."""
    return _shown_conflicts(Conflict.objects.filter(pk=conflict_id), mode=mode).first()


def list_conflicts(*, mode: PrivacyMode) -> QuerySet[Conflict]:
    """The conflicts, open ones first; without the PIN those that touch no NSFW entry."""
    return _shown_conflicts(Conflict.objects.all(), mode=mode).order_by(
        F("closed_at").desc(nulls_first=True), "detected_at"
    )


def _open_conflicts() -> QuerySet[Conflict]:
    return Conflict.objects.filter(closed_at__isnull=True)


def _open_conflicts_seen(*, mode: PrivacyMode) -> tuple[int, bool]:
    """How many open conflicts the mode may see, and whether another one is open."""
    conflicts = list(_open_conflicts())
    if mode is PrivacyMode.PRIVATE:
        return len(conflicts), False
    shown = len(_apart_from_nsfw(conflicts, mode=mode))
    return shown, shown < len(conflicts)


def has_hidden_conflict(*, mode: PrivacyMode) -> bool:
    """Whether an open conflict waits that only the PIN shows: a bare yes or no."""
    return _open_conflicts_seen(mode=mode)[1]


def _comparison_columns(model: type[Model], *, owner: str | None) -> list[Field[Any, Any]]:
    return [
        column
        for column in model._meta.local_concrete_fields
        if not column.primary_key
        and column.attname != owner
        and column.name not in {"rev", "kind", "normalized", "sha256", "key"}
    ]


def _entry_target(column: Field[Any, Any]) -> bool:
    target = column.related_model
    return isinstance(column, ForeignKey) and isinstance(target, type) and issubclass(target, Entry)


type _Links = dict[str, set[UUID]]  # record ids by kind


def _record_id(value: object) -> UUID | None:
    if value not in (None, ""):
        with suppress(ValueError):
            return UUID(str(value))
    return None


@sensitive_variables()
def _links(record: dict[str, Any] | None) -> _Links:
    """The other records a version names, by kind (an entry of any module: `ENTRY_ENTITY`)."""
    children = record.get("children", {}) if record is not None else {}
    links: _Links = {}
    for label, rows in rows_of(record).items():
        model = django_apps.get_model(label)
        owner = entry_link(model) if label in children else None
        for column in _comparison_columns(model, owner=owner):
            target = column.related_model
            if not (isinstance(target, type) and issubclass(target, Model)):
                continue
            entity = vault.ENTRY_ENTITY if _entry_target(column) else target._meta.label_lower
            ids = {found for row in rows if (found := _record_id(row.get(column.attname)))}
            if ids:
                links.setdefault(entity, set()).update(ids)
    return links


@dataclass(frozen=True)
class _ConflictLinks:
    mode: PrivacyMode
    primary_names: dict[UUID, str] = field(repr=False)

    @sensitive_variables()
    def name_of(self, column: ForeignKey[Any, Any], value: object) -> str:
        """The name of the linked record. One not here or hidden from the mode: an entry
        reads "(chưa có ở máy này)", any other record its id."""
        if _entry_target(column):
            entry_id = _record_id(value)
            if entry_id is not None:
                return self.primary_names.get(entry_id, "(chưa có ở máy này)")
            return str(value)
        target = column.related_model
        if isinstance(target, type) and issubclass(target, Model):
            fields = {field.name for field in target._meta.concrete_fields}
            names = [name for name in ("name", "name_vi", "code") if name in fields]
            if names:
                with suppress(ValidationError):  # a held record may outlive an older schema
                    known = vault.records_apart_from_nsfw(target._meta.label_lower, mode=self.mode)
                    row = known.filter(pk=value).values_list(*names).first()
                    if row is not None:
                        return next((str(name) for name in row if name), str(value))
        return str(value)


@sensitive_variables()
def _text(column: Field[Any, Any], value: object, *, links: _ConflictLinks) -> str:
    """A value as text, the same whether it came from this database or a bundle."""
    if value is None or value == "":
        return "—"
    if column.choices:
        return str(dict(column.flatchoices).get(value, value))
    if isinstance(value, bool):
        return "Có" if value else "Không"
    if isinstance(value, datetime):
        return local_text(value, zone=timezone.get_current_timezone())
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(column, ForeignKey):
        return links.name_of(column, value)
    return str(value)


@dataclass(frozen=True)
class _ShownValue:
    text: str
    # Equal display names or minute-level dates can still identify different values.
    identity: str | tuple[tuple[str, ...], ...]


@sensitive_variables()
def _shown_value(column: Field[Any, Any], value: object, *, links: _ConflictLinks) -> _ShownValue:
    with suppress(ValidationError):  # shown as it came
        value = column.to_python(value)
    identity = value.astimezone(UTC).isoformat() if isinstance(value, datetime) else str(value)
    return _ShownValue(_text(column, value, links=links), identity)


@sensitive_variables()
def _row_fields(
    label: str, row: dict[str, Any], *, links: _ConflictLinks, child: bool = False
) -> dict[tuple[str, str], _ShownValue]:
    model = django_apps.get_model(label)
    owner = entry_link(model) if child else None
    return {
        (capfirst(str(column.verbose_name)), f"{label}.{column.attname}"): _shown_value(
            column, row[column.attname], links=links
        )
        for column in _comparison_columns(model, owner=owner)
        if column.attname in row
    }


@sensitive_variables()
def _flat(
    record: dict[str, Any] | None, *, links: _ConflictLinks
) -> dict[tuple[str, str], _ShownValue]:
    """A record as field → text: an entry's own and module fields, then one line per
    kind of child row."""
    if record is None:
        return {}
    if "entry" not in record:
        return _row_fields(record["model"], record["row"], links=links)
    flat = _row_fields("vault.entry", record["entry"], links=links)
    if record["module"] is not None:
        flat |= _row_fields(record["module"]["model"], record["module"]["row"], links=links)
    for label, rows in sorted(record["children"].items()):
        child_fields = [_row_fields(label, row, links=links, child=True) for row in rows]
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


# The stored number of a credit or an item, not its rank among those a mode sees: beside
# the ranks shown elsewhere it would tell that a hidden one stands before it.
_STORED_PLACES = frozenset({"people.credit.position", "collection.collectionitem.position"})
_PLACE_DIFFERS = "(khác nhau)"


@sensitive_variables()
def _comparison_rows(
    here: dict[tuple[str, str], _ShownValue],
    there: dict[tuple[str, str], _ShownValue],
    *,
    mode: PrivacyMode,
) -> list[ConflictRow]:
    """One row per field. Without the PIN a stored place shows only that it differs, or a
    conflict in the order alone would offer two versions that look alike."""
    absent = _ShownValue("—", "")
    rows = []
    for key in sorted(set(here) | set(there)):
        texts = here.get(key, absent).text, there.get(key, absent).text
        differs = here.get(key) != there.get(key)
        if mode is not PrivacyMode.PRIVATE and key[1] in _STORED_PLACES:
            if not differs:
                continue
            texts = _PLACE_DIFFERS, _PLACE_DIFFERS
        rows.append(ConflictRow(key[0], *texts, differs))
    return rows


@sensitive_variables()
def conflict_detail(conflict_id: UUID, *, mode: PrivacyMode) -> ConflictDetail | None:
    """Both versions field by field: this machine's now, and the other machine's; and
    what the resolve form needs."""
    conflict = get_conflict(conflict_id, mode=mode)
    if conflict is None:
        return None
    here_record = _current_record(conflict.entity, conflict.entity_id)
    incoming = conflict.incoming_item()
    there_record = incoming["record"]
    ids = set[UUID]().union(
        *(_links(record).get(vault.ENTRY_ENTITY, ()) for record in (here_record, there_record))
    )
    links = _ConflictLinks(mode, vault.dedup_primary_names(ids, mode=mode))
    here, there = _flat(here_record, links=links), _flat(there_record, links=links)
    rows = _comparison_rows(here, there, mode=mode)
    take_deletes = here_record is not None and incoming["record"] is None
    new_here = (
        new_here_for_conflict(conflict, mode=mode)
        if take_deletes and conflict.closed_at is None
        else []
    )
    return ConflictDetail(
        conflict, ConflictKind(conflict.kind).label, rows,
        here_rev=_record_rev(here_record), there_rev=UUID(incoming["rev"]),
        keep_deletes=here_record is None and incoming["record"] is not None,
        take_deletes=take_deletes,
        new_here_summary=_new_here_summary(new_here),
        new_here_digest=new_here_digest((d.entity, d.entity_id, d.rev) for d in new_here),
    )  # fmt: skip
