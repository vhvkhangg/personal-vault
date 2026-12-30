"""Two versions of one record, field by field and in the owner's words (docs/modules/sync.md → What
the page shows): the conflict page's two machines, and a backup beside now (`old_versions`). The
callers decide what a mode may see."""

from __future__ import annotations

import copy
import dataclasses
import json
from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from functools import cache, partial
from itertools import batched
from typing import Any, Protocol
from uuid import UUID

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db.models import Field, ForeignKey, JSONField, Model
from django.utils import timezone
from django.utils.text import capfirst
from django.views.decorators.debug import sensitive_variables

from apps.sync import hooks
from apps.sync.models import Conflict, is_nsfw_entry
from apps.sync.records import entry_link, rows_of
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.clock import local_text
from shared.money import format_amount
from shared.partial_date import PartialDateField
from shared.partial_date import show as show_partial_date
from shared.plain_json import encode
from shared.privacy import PrivacyMode
from shared.work_place import format_decimal

EMPTY = "—"
# What a field's `to_python` raises on a value it cannot read (a day that is a number: TypeError).
_UNREADABLE = (ValidationError, TypeError, ValueError)

type Record = dict[str, Any]
type Links = dict[str, set[UUID]]  # record ids by kind
type FieldKey = tuple[str, str]  # its label, and "<model>.<column>" (a child group: its model)


class LinkNames(Protocol):
    """What the rows ask about the records a version names."""

    def name_of(self, column: Field[Any, Any], value: object) -> str: ...

    def name_of_record(self, kind: str, record_id: UUID, /) -> str:
        """For a field that names records without a foreign key (`hooks.register_named`)."""
        ...

    def row_of(self, column: Field[Any, Any], value: object) -> Mapping[str, Any] | None:
        """The linked record's row in its own table; None when it cannot be found."""
        ...


@dataclass(frozen=True)
class ComparisonRow:
    field: str
    here: str = dataclasses.field(repr=False)  # this machine, now
    there: str = dataclasses.field(repr=False)  # the other machine, or the backup
    differs: bool
    # What the owner picks a side for, one name for all the rows that go together:
    # "<model>.<column>", or a child group's model; "" for a row that is equal or never asked.
    choice: str = ""
    follows: str = ""  # the field of the row that has the buttons; "" for that row itself
    note: str = ""  # e.g. "(giữ như bây giờ)" on the NSFW row of an old version


@dataclass(frozen=True)
class ShownValue:
    text: str = dataclasses.field(repr=False)
    # Equal display names or minute-level dates can still identify different values.
    identity: str | tuple[tuple[str, ...], ...] = dataclasses.field(repr=False)


type Shown = dict[FieldKey, ShownValue]


def comparison_columns(model: type[Model], *, owner: str | None) -> list[Field[Any, Any]]:
    """The columns the page shows; `owner`: a child row's link to its own entry. An entry's kind
    never changes and stands above the rows; any other `kind` is the owner's own choice."""
    left_out = {"rev", "normalized", "sha256"} | ({"kind"} if model is Entry else set())
    return [
        column
        for column in model._meta.local_concrete_fields
        if not column.primary_key and column.attname != owner and column.name not in left_out
    ]


def linked_model(column: Field[Any, Any]) -> type[Model] | None:
    target = column.related_model
    return target if isinstance(target, type) and issubclass(target, Model) else None


def linked_kind(column: Field[Any, Any]) -> str | None:
    """The kind of record a column names (an entry of any module: `ENTRY_ENTITY`)."""
    target = linked_model(column)
    if target is None:
        return None
    return vault.ENTRY_ENTITY if issubclass(target, Entry) else target._meta.label_lower


def record_id(value: object) -> UUID | None:
    """The id a link holds, read as Django's field does. A bundle may hold it as a number: missed
    here, a link to an NSFW entry would show without the PIN."""
    if value is None or isinstance(value, bool):
        return None
    with suppress(ValueError):
        return UUID(int=value) if isinstance(value, int) else UUID(str(value))
    return None


@sensitive_variables()
def links_of(record: dict[str, Any] | None) -> Links:
    """The other records a version names, by kind: by a foreign key, or in a field whose module
    says which (`hooks.register_named`)."""
    children = record.get("children", {}) if record is not None else {}
    links: Links = {}
    for label, rows in rows_of(record).items():
        model = django_apps.get_model(label)
        owner = entry_link(model) if label in children else None
        for column in comparison_columns(model, owner=owner):
            kind = linked_kind(column)
            if kind is None:
                continue
            ids = {found for row in rows if (found := record_id(row.get(column.attname)))}
            if ids:
                links.setdefault(kind, set()).update(ids)
    for _, named in _named_by_fields(record):
        for kind, named_ids in named.items():
            links.setdefault(kind, set()).update(named_ids)
    return links


@sensitive_variables()
def _named_by_fields(
    record: Record | None,
) -> list[tuple[hooks.NamingField, Mapping[str, Collection[UUID]]]]:
    """Each field of a version that names records without a foreign key, with those it names."""
    return [
        (field, field.records(row.get(name)))
        for label, rows in rows_of(record).items()
        for name, field in hooks.naming_fields(label).items()
        for row in rows
    ]


@sensitive_variables()
def texts_when_lost(record: Record | None, lost: Collection[tuple[str, UUID]]) -> list[str]:
    """What the fields that name one of `lost` say of it, each text once."""
    return list(
        dict.fromkeys(
            field.when_lost
            for field, named in _named_by_fields(record)
            if any((kind, pk) in lost for kind, ids in named.items() for pk in ids)
        )
    )


def name_fields(model: type[Model]) -> list[str]:
    """Where a record that is no entry has its name: the first of these that is not empty."""
    fields = {field.name for field in model._meta.concrete_fields}
    return [name for name in ("name", "name_vi", "code") if name in fields]


@sensitive_variables()
def names_here(kind: str, ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, str]:
    """The names of those of `ids` that are here, that the mode may name and that have one."""
    names: dict[UUID, str] = {}
    fields = name_fields(django_apps.get_model(kind))
    custom = None if kind == vault.ENTRY_ENTITY or fields else hooks.names_for(kind)
    for chunk in batched(ids, 500, strict=False):
        if kind == vault.ENTRY_ENTITY:
            names |= vault.dedup_primary_names(chunk, mode=mode)
        elif fields:
            known = vault.records_apart_from_nsfw(kind, mode=mode).filter(pk__in=chunk)
            for pk, *found in known.order_by().values_list("pk", *fields):
                if any(found):
                    names[pk] = next(str(name) for name in found if name)
        elif custom is not None:
            names |= custom(chunk, mode=mode)
    return names


@sensitive_variables()
def row_here(column: Field[Any, Any], value: object, *, mode: PrivacyMode) -> dict[str, Any] | None:
    """The linked record as it is here, unless the mode may not see it."""
    target, found = linked_model(column), record_id(value)
    if target is None or found is None:
        return None
    rows = vault.records_apart_from_nsfw(target._meta.label_lower, mode=mode).filter(pk=found)
    if issubclass(target, Entry):  # its own mark counts too, not only those of its links
        entries = vault.records_apart_from_nsfw(vault.ENTRY_ENTITY, mode=mode)
        rows = rows.filter(pk__in=entries.values("pk"))
    row: dict[str, Any] | None = rows.values().first()
    return row


@sensitive_variables()
def _text(column: Field[Any, Any], value: object, *, links: LinkNames) -> str:
    """A value as text, the same whether it came from this database, a bundle or a backup."""
    if value is None or value == "":
        return EMPTY
    if column.choices:
        return str(dict(column.flatchoices).get(value, value))
    if isinstance(value, bool):
        return "Có" if value else "Không"
    if isinstance(value, Decimal):
        return format_decimal(value)
    if isinstance(value, datetime):
        return local_text(value, zone=timezone.get_current_timezone())
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(column, PartialDateField):
        if isinstance(value, str):
            with suppress(ValueError):
                return show_partial_date(value)
        return str(value)
    if isinstance(column, ForeignKey):
        return links.name_of(column, value)
    return str(value)


@sensitive_variables()
def _amount_text(
    value: int, path: tuple[str, ...], model: type[Model], row: Mapping[str, Any], *,
    links: LinkNames,
) -> str:  # fmt: skip
    """An amount in the form a field accepts. The stored number is in the currency's smallest unit:
    copied back as it is, 1500.00 USD would be a hundred times too much."""
    found: Mapping[str, Any] | None = row
    for name in path:
        column = model._meta.get_field(name)
        assert isinstance(column, ForeignKey)  # noqa: S101 - what `register_amounts` promises
        found = None if found is None else links.row_of(column, found.get(column.attname))
        model = column.related_model
    if found is None:
        return f"{value} (đơn vị nhỏ nhất)"
    return f"{format_amount(value, minor_units=found['minor_units'])} {found['code']}"


@sensitive_variables()
def _shown_value(
    column: Field[Any, Any], row: Mapping[str, Any], *, links: LinkNames
) -> ShownValue:
    value: object = row[column.attname]
    with suppress(*_UNREADABLE):  # shown as it came
        value = column.to_python(value)
    if isinstance(value, datetime):
        identity = value.astimezone(UTC).isoformat()
    elif isinstance(value, Decimal):
        identity = format_decimal(value)
    elif isinstance(column, JSONField):  # the order of its keys says nothing
        identity = json.dumps(value, sort_keys=True, ensure_ascii=False)
    else:
        identity = str(value)
    label = column.model._meta.label_lower
    path = hooks.path_to_currency(label, column.name)
    if path is not None and isinstance(value, int):
        return ShownValue(_amount_text(value, path, column.model, row, links=links), identity)
    words = hooks.words_for(label, column.name)
    if words is not None:
        return ShownValue(words(value, name_of=links.name_of_record) or EMPTY, identity)
    return ShownValue(_text(column, value, links=links), identity)


@sensitive_variables()
def _row_fields(
    label: str, row: Mapping[str, Any], *, links: LinkNames, child: bool = False
) -> Shown:
    model = django_apps.get_model(label)
    owner = entry_link(model) if child else None
    return {
        (capfirst(str(column.verbose_name)), f"{label}.{column.attname}"): _shown_value(
            column, row, links=links
        )
        for column in comparison_columns(model, owner=owner)
        if column.attname in row
    }


@cache
def order_that_counts(label: str) -> list[str]:
    """The model's own order when it asks the id: of two follow decisions of one day the later one
    is the current, which their contents do not tell. Else empty."""
    ordering = [str(name) for name in django_apps.get_model(label)._meta.ordering]
    return ordering if {"id", "-id"} & set(ordering) else []


@sensitive_variables()
def in_own_order(label: str, rows: list[Record]) -> list[Record]:
    model = django_apps.get_model(label)
    for name in reversed(order_that_counts(label)):  # a sort keeps the order of what is equal
        column = model._meta.get_field(name.removeprefix("-"))
        rows = sorted(rows, key=partial(_place_by, column), reverse=name.startswith("-"))
    return rows


@sensitive_variables()
def _place_by(column: Field[Any, Any], row: Record) -> tuple[bool, Any]:
    """The value as Django's field reads it, for a bundle may hold an id as a number; one that an
    older app did not send, or that this app cannot read, comes before the others."""
    with suppress(*_UNREADABLE):
        value = column.to_python(row.get(column.attname))
        return value is not None, value
    return False, None


@sensitive_variables()
def shown(record: Record | None, *, links: LinkNames) -> Shown:
    """A record as field → text: an entry's own and module fields, then one line per kind of
    child row, its rows in their own order when that says something."""
    if record is None:
        return {}
    if "entry" not in record:
        return _row_fields(record["model"], record["row"], links=links)
    found = _row_fields(vault.ENTRY_ENTITY, record["entry"], links=links)
    if record["module"] is not None:
        found |= _row_fields(record["module"]["model"], record["module"]["row"], links=links)
    for label, rows in sorted(record["children"].items()):
        child_fields = [
            _row_fields(label, row, links=links, child=True) for row in in_own_order(label, rows)
        ]
        lines = [
            " · ".join(f"{key[0]}: {value.text}" for key, value in fields.items())
            for fields in child_fields
        ]
        identity = [
            tuple(str(value.identity) for value in fields.values()) for fields in child_fields
        ]
        if not order_that_counts(label):
            lines.sort()
            identity.sort()
        group = capfirst(str(django_apps.get_model(label)._meta.verbose_name_plural))
        found[group, label] = ShownValue(" | ".join(lines), tuple(identity))
    return found


# The stored number of a credit or an item, not its rank among those a mode sees: beside
# the ranks shown elsewhere it would tell that a hidden one stands before it.
STORED_PLACES = frozenset({"people.credit.position", "collection.collectionitem.position"})
_PLACE_DIFFERS = "(khác nhau)"

# Backup comparison and taking an old version back (docs/modules/sync.md → S9a, S9b).
IN_TRASH_FIELD = f"{vault.ENTRY_ENTITY}.deleted_at"
MEDIA_IN_TRASH_FIELD = "media.media.deleted_at"
IN_TRASH_FIELDS = frozenset({IN_TRASH_FIELD, MEDIA_IN_TRASH_FIELD})
NSFW_FIELD = f"{vault.ENTRY_ENTITY}.nsfw"
NOT_COUNTED = STORED_PLACES | {f"{vault.ENTRY_ENTITY}.updated_at"}
TAKE_BACK_NEVER_ASKED = frozenset(
    {
        NSFW_FIELD,
        f"{vault.ENTRY_ENTITY}.created_at",
        f"{vault.ENTRY_ENTITY}.updated_at",
        *IN_TRASH_FIELDS,
        *STORED_PLACES,
        "vault.currency.code",
        "vault.currency.minor_units",
    }
)
KEPT_AS_NOW = "(giữ như bây giờ)"


class WhyNot(StrEnum):
    """Why a record present in both a backup and here now cannot be taken back."""

    CONFLICT = "conflict"
    NSFW_THEN = "nsfw_then"
    NSFW_THEN_IN_TRASH = "nsfw_then_in_trash"
    NSFW_LINK_THEN = "nsfw_link_then"
    NSFW_TAG_THEN = "nsfw_tag_then"
    NOTHING = "nothing"


WHY_NOT_TEXTS: dict[WhyNot, str] = {
    WhyNot.CONFLICT: (
        "Mục này đang có xung đột chờ bạn chọn. Giải quyết xung đột đó trước rồi hãy lấy lại."
    ),
    WhyNot.NSFW_THEN: (
        "Khi đó mục này là NSFW, bây giờ thì không. Đánh dấu NSFW cho nó trước rồi hãy lấy lại."
    ),
    WhyNot.NSFW_THEN_IN_TRASH: (
        "Khi đó mục này là NSFW, bây giờ thì không. "
        "Lấy nó ra khỏi thùng rác và đánh dấu NSFW trước rồi hãy lấy lại."
    ),
    WhyNot.NSFW_LINK_THEN: (
        "Khi đó nó thuộc về một mục NSFW, bây giờ thì không. "
        "Đánh dấu NSFW cho mục đó trước rồi hãy lấy lại."
    ),
    WhyNot.NSFW_TAG_THEN: (
        "Khi đó tên này chỉ dùng cho mục NSFW nên không lấy lại ở đây được. "
        "Muốn dùng lại thì tự đổi tên."
    ),
    WhyNot.NOTHING: "Không có gì để lấy lại.",
}


@sensitive_variables()
def plain_record(record: Record) -> Record:
    """A record of the database in the form a backup's records have."""
    plain: Record = json.loads(json.dumps(record, default=encode))
    return plain


@sensitive_variables()
def in_trash(record: Record | None) -> bool:
    if record is None:
        return False
    if "entry" in record:
        return record["entry"]["deleted_at"] is not None
    return record["row"].get("deleted_at") is not None


class _IdsOnly:
    """Minimal `LinkNames` for computing choices without loading display names."""

    def name_of(self, column: Field[Any, Any], value: object) -> str:
        return str(value)

    def name_of_record(self, kind: str, record_id: UUID, /) -> str:
        return str(record_id)

    def row_of(self, column: Field[Any, Any], value: object) -> Mapping[str, Any] | None:
        return None


_IDS_ONLY = _IdsOnly()


@sensitive_variables()
def backup_rows(now: Shown, then: Shown) -> list[ComparisonRow]:
    """One row per field for a backup beside now. Columns that do not count as a change are not
    marked; differing askable rows get their choice (grouped with fields that belong together);
    a differing NSFW row says it stays as it is now."""
    absent = ShownValue(EMPTY, "")
    on_both = bool(now) and bool(then)
    rows = []
    for key in sorted(now.keys() | then.keys()):
        here, there = now.get(key, absent), then.get(key, absent)
        differs = now.get(key) != then.get(key)
        if key in now and key in then:  # of a record gone or new, every row differs
            if key[1] in NOT_COUNTED:
                differs = False
            elif key[1] in IN_TRASH_FIELDS:
                differs = (here.text == EMPTY) != (there.text == EMPTY)
        choice = (
            _together(key[1])[0]
            if on_both and differs and key[1] not in TAKE_BACK_NEVER_ASKED
            else ""
        )
        note = KEPT_AS_NOW if on_both and differs and key[1] == NSFW_FIELD else ""
        rows.append(ComparisonRow(key[0], here.text, there.text, differs, choice, note=note))
    return _under_the_first(rows)


@sensitive_variables()
def backup_choices(now: Record, then: Record) -> frozenset[str]:
    """The choices the backup record's page offers for `now` beside `then`."""
    return choices_of(backup_rows(shown(now, links=_IDS_ONLY), shown(then, links=_IDS_ONLY)))


@sensitive_variables()
def lost_links(then: Record | None) -> frozenset[UUID]:
    """The ids in `links_of(then)` that are not here now (an entry in the trash counts as here).
    Only for callers that already asked for PRIVATE."""
    if then is None:
        return frozenset()
    missing: set[UUID] = set()
    for kind, ids in links_of(then).items():
        if not ids:
            continue
        present: set[UUID] = set()
        rows = vault.records_apart_from_nsfw(kind, mode=PrivacyMode.PRIVATE)
        for chunk in batched(ids, 500, strict=False):
            present.update(rows.filter(pk__in=chunk).order_by().values_list("pk", flat=True))
        for pk in ids:
            if pk not in present:
                missing.add(pk)
    return frozenset(missing)


@sensitive_variables()
def linked_entry_hidden_then(
    then: Record, now: Record, then_records: Mapping[tuple[str, UUID], Record]
) -> bool:
    """Whether a non-entry record linked an NSFW entry in the backup and links none here now.
    Only for callers that already asked for PRIVATE."""
    then_entries = links_of(then).get(vault.ENTRY_ENTITY, set())
    had_nsfw_then = False
    for pk in then_entries:
        if is_nsfw_entry(then_records.get((vault.ENTRY_ENTITY, pk))):
            had_nsfw_then = True
            break
    if not had_nsfw_then:
        return False
    now_entries = links_of(now).get(vault.ENTRY_ENTITY, set())
    if not now_entries:
        return True
    return not Entry._base_manager.filter(pk__in=now_entries, nsfw=True).exists()


@sensitive_variables()
def _tag_or_group_hidden_then(
    entity: str, entity_id: UUID, then_records: Mapping[tuple[str, UUID], Record]
) -> bool:
    """Whether a tag (or a group: any of its tags) sat in the backup on an NSFW entry and on no
    normal entry outside the trash: taking it back gives it a new rev here, which would count as a
    name given here and show it in PUBLIC."""
    tag_ids: set[UUID] = set()
    if entity == vault.TAG_ENTITY:
        tag_ids.add(entity_id)
    else:
        for (kind, pk), rec in then_records.items():
            if kind == vault.TAG_ENTITY and record_id(rec["row"].get("group_id")) == entity_id:
                tag_ids.add(pk)
    if not tag_ids:
        return False
    on_nsfw = False
    for (kind, _), rec in then_records.items():
        if kind != vault.ENTRY_ENTITY:
            continue
        entry_tags = rec.get("children", {}).get("vault.entrytag", ())
        has_tag = False
        for row in entry_tags:
            if record_id(row.get("tag_id")) in tag_ids:
                has_tag = True
                break
        if not has_tag:
            continue
        if is_nsfw_entry(rec):
            on_nsfw = True
        elif not in_trash(rec):
            return False
    return on_nsfw


@sensitive_variables()
def take_back_check(
    entity: str,
    entity_id: UUID,
    *,
    then: Record | None,
    now: Record | None,
    then_records: Mapping[tuple[str, UUID], Record],
    choices: Collection[str],
) -> tuple[WhyNot | None, UUID | None]:
    """The one decision on whether a record present in both a backup and here now can be taken
    back, used by the page and again inside the write transaction. Returns `(why_not, conflict_id)`
    (`(None, None)` when it can be taken back or when absent on either side). Only for callers
    that already asked for PRIVATE."""
    if then is None or now is None:
        return None, None
    conflict_id = (
        Conflict.objects.filter(entity=entity, entity_id=entity_id, closed_at__isnull=True)
        .values_list("pk", flat=True)
        .first()
    )
    if conflict_id is not None:
        return WhyNot.CONFLICT, conflict_id
    if entity == vault.ENTRY_ENTITY:
        if is_nsfw_entry(then) and not is_nsfw_entry(now):
            return (WhyNot.NSFW_THEN_IN_TRASH if in_trash(now) else WhyNot.NSFW_THEN), None
    elif entity in (vault.TAG_ENTITY, vault.TAG_GROUP_ENTITY):
        if _tag_or_group_hidden_then(entity, entity_id, then_records):
            return WhyNot.NSFW_TAG_THEN, None
    elif linked_entry_hidden_then(then, now, then_records):
        return WhyNot.NSFW_LINK_THEN, None
    if not choices and not in_trash(now):
        return WhyNot.NOTHING, None
    return None, None


@sensitive_variables()
def comparison_rows(
    here: Shown, there: Shown, *, mode: PrivacyMode, never_asked: Collection[str] = ()
) -> list[ComparisonRow]:
    """One row per field, those that differ with their choice unless `never_asked`. Without the
    PIN a stored place shows only that it differs, or a conflict in the order alone would offer
    two versions that look alike."""
    absent = ShownValue(EMPTY, "")
    rows = []
    for key in sorted(set(here) | set(there)):
        texts = here.get(key, absent).text, there.get(key, absent).text
        differs = here.get(key) != there.get(key)
        if mode is not PrivacyMode.PRIVATE and key[1] in STORED_PLACES:
            if not differs:
                continue
            texts = _PLACE_DIFFERS, _PLACE_DIFFERS
        choice = _together(key[1])[0] if differs and key[1] not in never_asked else ""
        rows.append(ComparisonRow(key[0], *texts, differs, choice))
    return _under_the_first(rows)


def _together(field: str) -> tuple[str, ...]:
    """The fields the owner picks with this one, itself among them."""
    return hooks.group_of(field) or (field,)


@sensitive_variables()
def _under_the_first(rows: list[ComparisonRow]) -> list[ComparisonRow]:
    """The rows of one choice right under its first one, which has the buttons."""
    first: dict[str, int] = {}
    for place, row in enumerate(rows):
        if row.choice:
            first.setdefault(row.choice, place)
    placed = sorted((first.get(row.choice, place), place) for place, row in enumerate(rows))
    return [
        rows[place]
        if place == leader
        else dataclasses.replace(rows[place], follows=rows[leader].field)
        for leader, place in placed
    ]


def choices_of(rows: Iterable[ComparisonRow]) -> frozenset[str]:
    return frozenset(row.choice for row in rows if row.choice)


@sensitive_variables()
def with_fields_of(base: Record, other: Record, choices: Collection[str]) -> Record:
    """A copy of `base` with those choices taken from `other`, another version of the same record:
    a list whole, a column with all that goes with it. A column `other` does not have (an older
    app sent it) stays; a list it does not have is empty."""
    mixed = copy.deepcopy(base)
    for field in {each for choice in choices for each in _together(choice)}:
        label, _, column = field.rpartition(".")
        if "." not in label:  # "<app>.<model>": the kind of a child row
            mixed["children"][field] = copy.deepcopy(other["children"].get(field, []))
            continue
        # The form a name is searched by is no row of its own: it goes with the name.
        columns = (column, "normalized") if column == "name" else (column,)
        mine, theirs = _own_row(mixed, label), _own_row(other, label)
        mine.update({name: theirs[name] for name in columns if name in theirs})
    return mixed


@sensitive_variables()
def _own_row(record: Record, label: str) -> Record:
    """The one row a record has in this table (not a child row)."""
    if "entry" not in record:
        row = record["row"]
    elif label == vault.ENTRY_ENTITY:
        row = record["entry"]
    else:
        row = record["module"]["row"]
    found: Record = row
    return found
