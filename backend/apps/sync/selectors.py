"""This machine's sync status for admin and the command (docs/modules/sync.md → Slices
2-4): names, numbers, times, counts and fixed messages only, never a record value; and
the conflict queue, where a conflict that touches an NSFW entry shows with the PIN only."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from itertools import batched
from typing import Any
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db.models import Count, F, Field, Q, QuerySet
from django.views.decorators.debug import sensitive_variables

from apps.sync import adapters, comparison, hooks
from apps.sync import keys as sync_keys
from apps.sync.comparison import ComparisonRow, Links, links_of
from apps.sync.models import (
    ASKABLE,
    KEY_STORE_UNREADABLE_MESSAGE,
    BackupProblem,
    Conflict,
    ConflictKind,
    GiveUp,
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
    is_nsfw_entry,
    new_here_digest,
    took_map,
)
from apps.sync.records import current_record as _current_record
from apps.sync.records import record_reader as _record_reader
from apps.sync.records import record_rev as _record_rev
from apps.vault import selectors as vault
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
            texts = adapters.read_key_files(chosen)[0]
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
    """Where the keys are, compared without repairing anything; never a key."""
    try:
        stored = adapters.keys.get()
    except adapters.KeyStoreError:
        if in_files:
            return "có trong thư mục đồng bộ; Windows chưa cho đọc chìa khóa đã lưu trên máy này"
        return KEY_STORE_UNREADABLE_MESSAGE
    here = set(sync_keys.ring_lines(stored or ""))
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


def open_requests(*, mode: PrivacyMode) -> dict[str, GiveUp]:
    """Pending resend requests and own declarations, by machine name."""
    return {
        row.machine: row
        for row in GiveUp.objects.filter(before_sequence__isnull=True, asked_at__isnull=False)
    }


def _has_request_left(request: GiveUp) -> bool:
    return (
        request.asked_in is not None
        and not OutgoingBundle.objects.filter(pk=request.asked_in).exists()
    )


def _problems(own: str, *, mode: PrivacyMode) -> list[Problem]:
    requests = open_requests(mode=mode)
    problems = []
    for row in SyncProblem.objects.order_by("machine"):
        ask_sequence = row.sequence if row.machine != own and row.kind in ASKABLE else None
        message = _message(row)
        request = requests.get(row.machine)
        if ask_sequence is not None and request is not None:
            if _has_request_left(request):
                message = (
                    f"đã nhờ {row.machine} gửi lại từ gói {request.from_sequence}; "
                    f"chờ {row.machine} đồng bộ"
                )
            else:
                message = (
                    f"sẽ nhờ {row.machine} gửi lại từ gói {request.from_sequence} ở lần đồng bộ tới"
                )
        problems.append(Problem(row.machine, message, row.seen_at, ask_sequence))
    declaration = requests.get(own)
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
    a number would count NSFW ones: `waiting` is None, and the conflicts are those the mode may
    see."""
    machine = Machine.objects.first()
    waiting = (
        vault.list_changes(mode=PrivacyMode.PRIVATE).filter(sent_at__isnull=True).count()
        if mode is PrivacyMode.PRIVATE
        else None
    )
    folder, folder_state, key_text = _folder_status()
    status = MachineStatus(
        name=None if machine is None else machine.name,
        waiting=waiting,
        folder=folder,
        folder_state=folder_state,
        folder_fixed=settings.SYNC_DIR is not None,
        key_text=key_text,
    )
    if machine is None:
        return status
    open_conflicts, hidden_conflict = open_conflicts_seen(mode=mode)
    return replace(
        status,
        sequence=machine.sequence,
        last_push_at=machine.last_push_at,
        others=_others(machine.name),
        problems=_problems(machine.name, mode=mode),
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

NSFW_CHOICE = f"{vault.ENTRY_ENTITY}.nsfw"
# A mixed version gets the moment of the choice.
_NEVER_ASKED = frozenset({f"{vault.ENTRY_ENTITY}.updated_at"})


@dataclass(frozen=True)
class ConflictDetail:
    conflict: Conflict
    kind: str
    rows: list[ComparisonRow]
    # What the resolve form sends back (slice 5): the record's rev here (None: absent)
    # and the incoming rev; and which choice deletes the record on both machines.
    here_rev: UUID | None
    there_rev: UUID
    keep_deletes: bool
    take_deletes: bool
    new_here_summary: str = ""
    new_here_digest: str = ""
    here_nsfw: bool = False  # sent back too: the mark can come without a new rev
    can_pick: bool = False  # open, on both machines, and with something to choose
    preselected_there: frozenset[str] = frozenset()  # the choices that start on the other side

    @property
    def is_on_both(self) -> bool:
        return self.here_rev is not None and not self.take_deletes

    @property
    def asks_mark(self) -> bool:
        return self.can_pick and any(row.choice == NSFW_CHOICE for row in self.rows)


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


def nsfw_here(conflict: Conflict, *, mode: PrivacyMode) -> bool:
    """Whether this machine's version of `conflict` has the NSFW mark now. Without the PIN
    never: such a conflict does not show (`_apart_from_nsfw`)."""
    return mode is PrivacyMode.PRIVATE and is_nsfw_entry(
        _current_record(conflict.entity, conflict.entity_id)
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
    Hidden too: a delete that touches a hidden record, a version that names a tag or group
    hidden here or has a hidden record's unique key, and a version of a tag that no entry the
    mode sees has here, or of a group without such a tag: the name it brings may be for an
    NSFW entry. Fail closed: a record that names an entry unknown here, that is on neither
    machine any more or that this app cannot read is not among them."""
    readable: list[tuple[Conflict, dict[str, Any] | None, Links, Links]] = []
    by_entity: dict[str, set[UUID]] = {}
    named: Links = {}
    record_here = _record_reader()
    for conflict in conflicts:
        with suppress(LookupError, TypeError, ValueError, ValidationError):
            vault.records_apart_from_nsfw(conflict.entity, mode=mode)  # a kind this app knows
            record = conflict.incoming_item()["record"]
            links = links_of(record)
            own_links = links_of(record_here(conflict.entity, conflict.entity_id))
            if _has_key_of_a_hidden_one(conflict, record, mode=mode):
                continue
            readable.append((conflict, record, links, own_links))
            by_entity.setdefault(conflict.entity, set()).add(conflict.entity_id)
            for entity, ids in (*links.items(), *own_links.items()):
                named.setdefault(entity, set()).update(ids)
    allowed: set[UUID] = set()  # entries here without the mark, in the trash or not
    for chunk in batched(named.pop(vault.ENTRY_ENTITY, set()), 500, strict=False):
        allowed.update(vault.dedup_primary_names(chunk, mode=mode))
    hidden = {entity: _hidden_here(entity, ids, mode=mode) for entity, ids in named.items()}
    here = {key: _pks_here(key, ids, mode=PrivacyMode.PRIVATE) for key, ids in by_entity.items()}
    apart = {key: _pks_here(key, ids, mode=mode) for key, ids in by_entity.items()}
    used = {
        key: vault.used_tags_or_groups(key, by_entity.get(key, set()), mode=mode)
        for key in (vault.TAG_ENTITY, vault.TAG_GROUP_ENTITY)
    }

    def names_a_hidden_one(links: Links) -> bool:
        return any(ids & hidden.get(kind, set()) for kind, ids in links.items())

    shown: set[UUID] = set()
    for conflict, record, links, own_links in readable:
        entity, is_here = conflict.entity, conflict.entity_id in here[conflict.entity]
        if is_here and conflict.entity_id not in apart[entity]:
            continue
        if names_a_hidden_one(own_links):  # the conditions of a normal collection may
            continue
        if record is None:
            if not is_here or _delete_touches_a_hidden_one(conflict, mode=mode):
                continue
        elif (
            is_nsfw_entry(record)
            or (entity in used and conflict.entity_id not in used[entity])
            or not links.get(vault.ENTRY_ENTITY, set()) <= allowed
            or names_a_hidden_one(links)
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


def open_conflicts_seen(*, mode: PrivacyMode) -> tuple[int, bool]:
    """How many open conflicts the mode may see, and whether another one is open."""
    conflicts = list(_open_conflicts())
    if mode is PrivacyMode.PRIVATE:
        return len(conflicts), False
    shown = len(_apart_from_nsfw(conflicts, mode=mode))
    return shown, shown < len(conflicts)


def has_hidden_conflict(*, mode: PrivacyMode) -> bool:
    """Whether an open conflict waits that only the PIN shows: a bare yes or no."""
    return open_conflicts_seen(mode=mode)[1]


def records_in_conflict(entity: str) -> set[UUID]:
    """Ids with an open conflict for a kind that is never NSFW; returns ids only, for a
    yes-or-no guard."""
    return set(_open_conflicts().filter(entity=entity).values_list("entity_id", flat=True))


def incoming_conflict_links(entity: str, column: str) -> set[UUID]:
    """UUIDs named in `column` of open conflicts' incoming records, for a kind that is never
    NSFW; returns ids only, for a yes-or-no guard."""
    found: set[UUID] = set()
    for conflict in _open_conflicts().filter(entity=entity).only("incoming"):
        try:
            item = conflict.incoming_item()
        except ValueError, TypeError:
            continue
        if not isinstance(item, dict):
            continue
        record = item.get("record")
        if not isinstance(record, dict):
            continue
        row = record.get("row")
        if not isinstance(row, dict):
            continue
        raw_id = row.get(column)
        if isinstance(raw_id, str):
            try:
                found.add(UUID(raw_id))
            except ValueError:
                continue
    return found


_NOT_HERE = "(chưa có ở máy này)"


@dataclass(frozen=True)
class _ConflictLinks:
    """`comparison.LinkNames` for a conflict: only what this machine and the mode know."""

    mode: PrivacyMode
    primary_names: dict[UUID, str] = field(repr=False)

    @sensitive_variables()
    def name_of(self, column: Field[Any, Any], value: object) -> str:
        """The name of the linked record. One not here or hidden from the mode: an entry
        reads "(chưa có ở máy này)", so does a tag or group without the PIN (it may be one of
        NSFW entries on the other machine), any other record its id."""
        kind, found = comparison.linked_kind(column), comparison.record_id(value)
        return str(value) if kind is None or found is None else self.name_of_record(kind, found)

    @sensitive_variables()
    def name_of_record(self, kind: str, record_id: UUID, /) -> str:
        if kind == vault.ENTRY_ENTITY:
            return self.primary_names.get(record_id, _NOT_HERE)
        name = comparison.names_here(kind, [record_id], mode=self.mode).get(record_id)
        if name is not None:
            return name
        may_be_hidden = kind in (vault.TAG_ENTITY, vault.TAG_GROUP_ENTITY)
        if may_be_hidden and self.mode is not PrivacyMode.PRIVATE:
            return _NOT_HERE
        return str(record_id)

    def row_of(self, column: Field[Any, Any], value: object) -> dict[str, Any] | None:
        return comparison.row_here(column, value, mode=self.mode)


@dataclass(frozen=True)
class ConflictVersions:
    """A conflict's two records now, whole (None: absent there), and their rows for the page."""

    here: dict[str, Any] | None = field(repr=False)
    there: dict[str, Any] | None = field(repr=False)
    rows: list[ComparisonRow]

    @property
    def choices(self) -> frozenset[str]:
        """What the owner picks a side for: nothing when only one machine has the record."""
        if self.here is None or self.there is None:
            return frozenset()
        return comparison.choices_of(self.rows)


@sensitive_variables()
def conflict_versions(conflict: Conflict, *, mode: PrivacyMode) -> ConflictVersions:
    """For a conflict the mode may see (`get_conflict`)."""
    here = _current_record(conflict.entity, conflict.entity_id)
    there = conflict.incoming_item()["record"]
    ids = set[UUID]().union(
        *(links_of(record).get(vault.ENTRY_ENTITY, ()) for record in (here, there))
    )
    links = _ConflictLinks(mode, vault.dedup_primary_names(ids, mode=mode))
    rows = comparison.comparison_rows(
        comparison.shown(here, links=links), comparison.shown(there, links=links),
        mode=mode, never_asked=_NEVER_ASKED,
    )  # fmt: skip
    return ConflictVersions(here, there, rows)


@sensitive_variables()
def conflict_detail(conflict_id: UUID, *, mode: PrivacyMode) -> ConflictDetail | None:
    """Both versions field by field: this machine's now, and the other machine's; and
    what the resolve form needs."""
    conflict = get_conflict(conflict_id, mode=mode)
    if conflict is None:
        return None
    versions = conflict_versions(conflict, mode=mode)
    here_record, incoming = versions.here, conflict.incoming_item()
    only_there = is_nsfw_entry(incoming["record"]) and not is_nsfw_entry(here_record)
    take_deletes = here_record is not None and incoming["record"] is None
    new_here = (
        new_here_for_conflict(conflict, mode=mode)
        if take_deletes and conflict.closed_at is None
        else []
    )
    return ConflictDetail(
        conflict, ConflictKind(conflict.kind).label, versions.rows,
        here_rev=_record_rev(here_record), there_rev=UUID(incoming["rev"]),
        keep_deletes=here_record is None and incoming["record"] is not None,
        take_deletes=take_deletes,
        new_here_summary=_new_here_summary(new_here),
        new_here_digest=new_here_digest((d.entity, d.entity_id, d.rev) for d in new_here),
        here_nsfw=is_nsfw_entry(here_record),
        can_pick=conflict.closed_at is None and bool(versions.choices),
        preselected_there=versions.choices & {NSFW_CHOICE} if only_there else frozenset(),
    )  # fmt: skip
