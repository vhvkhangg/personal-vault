"""An opened backup beside this machine now: what is gone or changed since, and one record then and
now (docs/modules/sync.md → Looking into a backup (S9a)). Reads only. It names NSFW records too, so
every public function refuses any mode but PRIVATE before it looks at anything."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from functools import cache
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db import transaction
from django.db.models import DateField, Field, Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.sync import comparison, records, services
from apps.sync.comparison import (
    EMPTY,
    IN_TRASH_FIELDS,
    NOT_COUNTED,
    ComparisonRow,
    Record,
    comparison_columns,
    in_own_order,
    in_trash,
    order_that_counts,
    plain_record,
)
from apps.sync.comparison import WhyNot as WhyNot
from apps.sync.models import Tombstone, is_nsfw_entry, took_map
from apps.vault import selectors as vault
from apps.vault.models import EntryName, EntryPiece
from apps.vault.selectors import ENTRY_ENTITY
from apps.vault.services import SyncOperation
from shared.privacy import PrivacyMode
from shared.text import normalize_name, vietnamese_sort_key

type Key = tuple[str, UUID]  # the kind of a record and its id
type Records = Mapping[Key, Record]

_NAMES = EntryName._meta.label_lower
_EN_DASH = " \u2013 "
_EVERY_DELETE = Q()
LINKS_LEFT_EMPTY = "Những gì ghi “(đã mất)” không lấy lại được: chỗ đó sẽ để trống."


class State(StrEnum):
    """Of a record of the backup, or of this machine, as it is now. The list has the first three,
    in this order."""

    GONE = "gone"
    TRASHED = "trashed"  # in the trash now, and not then
    CHANGED = "changed"
    EQUAL = "equal"
    NEW = "new"  # not in the backup


_LISTED = (State.GONE, State.TRASHED, State.CHANGED)


@dataclass(frozen=True)
class Difference:
    entity: str
    entity_id: UUID
    state: State
    kind: str
    name: str = field(repr=False)  # the one in the backup


@dataclass(frozen=True)
class Differences:
    lines: list[Difference]  # those the search found
    gone: int  # and how many there are in all
    trashed: int
    changed: int


@dataclass(frozen=True)
class OldVersion:
    state: State
    model: str  # "<app>.<model>" of the record; of an entry, its module's
    kind: str
    name: str = field(repr=False)
    rows: list[ComparisonRow] = field(repr=False)  # `here`: now; `there`: in the backup
    gone_beside: dict[str, int]  # what went with a gone record, by kind
    lost_nsfw_mark: bool  # it had the mark then, and has it no more (or is gone)
    is_open_here: bool  # here, and not in the trash
    can_take_back: bool
    why_not: WhyNot | None
    conflict_id: UUID | None
    lost_texts: tuple[str, ...]  # what taking it back does where a row says "(đã mất)"
    lost_links: frozenset[UUID]
    rev: UUID | None
    is_nsfw: bool
    is_in_trash: bool

    @property
    def has_lost_links(self) -> bool:
        return bool(self.lost_texts)


@sensitive_variables()
@services.fixed_texts()  # the frames of a generator that fails are out of reach of the above
def differences(opened: services.OpenBackup, *, mode: PrivacyMode, search: str = "") -> Differences:
    """What is gone or changed since the backup. What is only here now is not in it."""
    _require_pin(mode)
    then = opened.records
    with transaction.atomic():  # one state; the work on it comes after, for others wait to write
        rows = list(records.every_record())
        taken = _taken_along(mode)
    now = {(entity, entity_id): plain_record(record) for entity, entity_id, record in rows}
    gone = then.keys() - now.keys()
    # Counted on the page of what they went with, when the backup has that one too.
    beside = set[Key]().union(*(keys & gone for taker, keys in taken.items() if taker in gone))
    name_of = _names_in(then)
    lines = []
    for key, record in then.items():
        state = _state(record, now.get(key))
        if state in _LISTED and key not in beside:
            lines.append(Difference(*key, state, _kind(record), _name(record, name_of)))
    totals = Counter(line.state for line in lines)
    wanted = normalize_name(search)
    found = [line for line in lines if _is_named(line, wanted, then, now)]
    return Differences(
        lines=sorted(found, key=_place_in_list),
        gone=totals[State.GONE], trashed=totals[State.TRASHED], changed=totals[State.CHANGED],
    )  # fmt: skip


@sensitive_variables()
@services.fixed_texts()
def old_version(
    opened: services.OpenBackup, entity: str, entity_id: UUID, *, mode: PrivacyMode
) -> OldVersion | None:
    """One record in the backup and now; None when it is in neither, or `entity` is no kind of
    record."""
    _require_pin(mode)
    if entity not in vault.RECORD_LABELS:
        return None
    key = entity, entity_id
    then = opened.records.get(key)
    with transaction.atomic():  # its links and deletes too: one gone in between would look lost
        current = records.current_record(entity, entity_id)
        now = None if current is None else plain_record(current)
        record = now if then is None else then
        if record is None:
            return None
        links = _LinksThenAndNow.of(then, now, opened.records, mode=mode)
        names = links.entry_name_here if then is None else _names_in(opened.records)
        state = _state(then, now)
        now_shown = comparison.shown(now, links=links)
        links.lost.clear()
        links.lost_in_fields.clear()
        then_shown = comparison.shown(then, links=links)
        rows = comparison.backup_rows(now_shown, then_shown)
        why_not, conflict_id = comparison.take_back_check(
            entity,
            entity_id,
            then=then,
            now=now,
            then_records=opened.records,
            choices=comparison.choices_of(rows),
        )
        return OldVersion(
            state=state,
            model=record["entry"]["kind"] if "entry" in record else record["model"],
            kind=_kind(record),
            name=_name(record, names),
            rows=rows,
            gone_beside=_gone_beside(key, opened.records, mode) if state is State.GONE else {},
            lost_nsfw_mark=is_nsfw_entry(then) and not is_nsfw_entry(now),
            is_open_here=now is not None and not in_trash(now),
            can_take_back=then is not None and now is not None and why_not is None,
            why_not=why_not,
            conflict_id=conflict_id,
            lost_texts=() if then is None or now is None else links.lost_texts(then),
            lost_links=comparison.lost_links(then),
            rev=records.record_rev(current),
            is_nsfw=is_nsfw_entry(now),
            is_in_trash=in_trash(now),
        )


@sensitive_variables()
@services.fixed_texts()
def entry_name_now(entry_id: UUID, *, mode: PrivacyMode) -> str | None:
    """The name of an entry that is on this machine, in the trash too; None when it is not."""
    _require_pin(mode)
    entry = records.current_record(ENTRY_ENTITY, entry_id)
    return None if entry is None else _primary_name(entry) or EMPTY


def _require_pin(mode: PrivacyMode) -> None:
    if mode is not PrivacyMode.PRIVATE:
        raise services.NeedsPin


# --- what counts as different ------------------------------------------------------------------


@sensitive_variables()
def _state(then: Record | None, now: Record | None) -> State:
    if then is None:
        return State.NEW
    if now is None:
        return State.GONE
    if in_trash(now) and not in_trash(then):
        return State.TRASHED
    return State.EQUAL if then == now or _content(then) == _content(now) else State.CHANGED


@cache
def _content_columns(label: str, *, child: bool) -> list[tuple[str, str]]:
    """The columns whose value counts, each with its full name."""
    model = django_apps.get_model(label)
    columns = comparison_columns(model, owner=records.entry_link(model) if child else None)
    names = [(column.attname, f"{label}.{column.attname}") for column in columns]
    return [(column, name) for column, name in names if name not in NOT_COUNTED]


@sensitive_variables()
def _content(record: Record) -> dict[str, list[tuple[object, ...]]]:
    """All that counts of a record, by model. Child rows count without their ids: a tag taken off
    and put on again is the same."""
    children = record.get("children", {})
    content = {}
    for label, rows in records.rows_of(record).items():
        columns = _content_columns(label, child=label in children)
        values = [
            tuple(
                row[column] is not None if name in IN_TRASH_FIELDS else row[column]
                for column, name in columns
            )
            for row in in_own_order(label, rows)
        ]
        content[label] = values if order_that_counts(label) else sorted(values, key=repr)
    return content


# --- names -------------------------------------------------------------------------------------

type NameOfEntry = Callable[[UUID], str | None]


@sensitive_variables()
def _kind(record: Record) -> str:
    if "entry" in record:
        return vault.kind_label(record["entry"]["kind"])
    return vault.record_label(record["model"])


@sensitive_variables()
def _primary_name(record: Record) -> str | None:
    names = record["children"].get(_NAMES, [])
    return next((name["text"] for name in names if name["is_primary"]), None)


@sensitive_variables()
def _names_in(found: Records) -> NameOfEntry:
    @sensitive_variables()
    def name_of(entry_id: UUID) -> str | None:
        entry = found.get((ENTRY_ENTITY, entry_id))
        return None if entry is None else _primary_name(entry)

    return name_of


@sensitive_variables()
def _name(record: Record, name_of: NameOfEntry) -> str:
    """An entry's primary name; another record's own, or else the entries it links and its date."""
    if "entry" in record:
        return _primary_name(record) or EMPTY
    model, row = django_apps.get_model(record["model"]), record["row"]
    if not issubclass(model, EntryPiece):
        own = next((row[name] for name in comparison.name_fields(model) if row[name]), None)
        if own is not None:
            return str(own)
    columns = model._meta.local_concrete_fields
    linked = [
        name_of(found)
        for column in columns
        if comparison.linked_kind(column) == ENTRY_ENTITY
        and (found := comparison.record_id(row.get(column.attname))) is not None
    ]
    days = (
        column.to_python(row[column.attname])
        for column in columns
        if isinstance(column, DateField) and row.get(column.attname)
    )
    parts = [*linked, _part_place(model, row), _day_text(next(days, None))]
    return _EN_DASH.join(part for part in parts if part) or EMPTY


def _part_place(model: type[Any], row: Mapping[str, Any]) -> str:
    return model.place_from_row(row) if issubclass(model, EntryPiece) else ""


@sensitive_variables()
def _day_text(day: date | None) -> str:
    if isinstance(day, datetime):
        day = timezone.localtime(day)
    return "" if day is None else day.strftime("%d/%m/%Y")


@sensitive_variables()
def _is_named(line: Difference, wanted: str, then: Records, now: Records) -> bool:
    """Whether the search finds a line: an entry by any name it had then or has now."""
    names = [line.name]
    if line.entity == ENTRY_ENTITY:
        key = line.entity, line.entity_id
        versions = [found[key] for found in (then, now) if key in found]
        names = [name["text"] for entry in versions for name in entry["children"].get(_NAMES, [])]
    return not wanted or any(wanted in normalize_name(name) for name in names)


@sensitive_variables()
def _place_in_list(line: Difference) -> tuple[object, ...]:
    return (
        _LISTED.index(line.state),
        line.entity != ENTRY_ENTITY,
        vietnamese_sort_key(line.name),
        line.entity_id,  # two of one name: always in the same order
    )


# --- what is gone with another -----------------------------------------------------------------


def _taken_along(mode: PrivacyMode, only: Q = _EVERY_DELETE) -> dict[Key, set[Key]]:
    """What each delete took with it, through every level, as the delete itself noted: the newest
    one made here, and the one received."""
    made = vault.list_changes(mode=mode).filter(only, operation=SyncOperation.TOMBSTONE)
    taken: dict[Key, set[Key]] = {}
    for entity, entity_id, took in made.values_list("entity", "entity_id", "took"):
        taken.setdefault((entity, entity_id), set(took_map(took)))  # the newest comes first
    received = Tombstone.objects.filter(only)
    for entity, entity_id, took in received.values_list("entity", "entity_id", "took"):
        taken.setdefault((entity, entity_id), set()).update(took_map(took))
    return taken


@sensitive_variables()
def _gone_beside(key: Key, then: Records, mode: PrivacyMode) -> dict[str, int]:
    """How many records of the backup went with a gone one, by kind."""
    one = Q(entity=key[0], entity_id=key[1])
    taken = _taken_along(mode, one).get(key, set()) & then.keys()
    here = records.record_ids() if taken else {}
    gone = [(kind, pk) for kind, pk in taken if pk not in here[kind]]
    counts = Counter(_kind(then[each]) for each in gone)
    return dict(sorted(counts.items(), key=lambda pair: vietnamese_sort_key(pair[0])))


# --- one record, row by row --------------------------------------------------------------------


@dataclass(frozen=True)
class _LinksThenAndNow:
    """`comparison.LinkNames` for a backup: a linked record as it is here, else as it was then."""

    mode: PrivacyMode
    names: dict[Key, str] = field(repr=False)  # of the linked records that are here
    then: Records = field(repr=False)
    # Shown as "(đã mất)": as a link, and by a field that names records (`hooks.register_named`).
    lost: set[Key] = field(default_factory=set, repr=False)
    lost_in_fields: set[Key] = field(default_factory=set, repr=False)

    @classmethod
    @sensitive_variables()
    def of(
        cls, one: Record | None, other: Record | None, then: Records, *, mode: PrivacyMode
    ) -> _LinksThenAndNow:
        ids: comparison.Links = {}
        for record in (one, other):
            for kind, found in comparison.links_of(record).items():
                ids.setdefault(kind, set()).update(found)
        names = {
            (kind, pk): name
            for kind, found in ids.items()
            for pk, name in comparison.names_here(kind, found, mode=mode).items()
        }
        return cls(mode, names, then)

    @sensitive_variables()
    def entry_name_here(self, entry_id: UUID) -> str | None:
        return self.names.get((ENTRY_ENTITY, entry_id))

    @sensitive_variables()
    def name_of(self, column: Field[Any, Any], value: object) -> str:
        kind, found = comparison.linked_kind(column), comparison.record_id(value)
        if kind is None or found is None:
            return str(value)
        return self._name_or_lost((kind, found), self.lost)

    @sensitive_variables()
    def name_of_record(self, kind: str, record_id: UUID, /) -> str:
        return self._name_or_lost((kind, record_id), self.lost_in_fields)

    @sensitive_variables()
    def _name_or_lost(self, key: Key, lost: set[Key]) -> str:
        name = self.names.get(key)
        if name is not None:
            return name
        gone = self.then.get(key)
        if gone is None:
            return str(key[1])
        lost.add(key)
        return f"{_name(gone, _names_in(self.then))} (đã mất)"

    @sensitive_variables()
    def lost_texts(self, then: Record | None) -> tuple[str, ...]:
        """What the page says of those shown as lost: a link is emptied, a field says it itself."""
        links = (LINKS_LEFT_EMPTY,) if self.lost else ()
        return (*links, *comparison.texts_when_lost(then, self.lost_in_fields))

    @sensitive_variables()
    def row_of(self, column: Field[Any, Any], value: object) -> Mapping[str, Any] | None:
        here = comparison.row_here(column, value, mode=self.mode)
        if here is not None:
            return here
        kind, found = comparison.linked_kind(column), comparison.record_id(value)
        target = comparison.linked_model(column)
        if kind is None or found is None or target is None:
            return None
        rows = records.rows_of(self.then.get((kind, found))).get(target._meta.label_lower, [])
        return rows[0] if rows else None
