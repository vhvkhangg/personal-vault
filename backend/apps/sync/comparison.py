"""Two versions of one record, field by field and in the owner's words (docs/modules/sync.md → What
the page shows): the conflict page's two machines, and a backup beside now (`old_versions`). The
callers decide what a mode may see."""

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import batched
from typing import Any, Protocol
from uuid import UUID

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db.models import Field, ForeignKey, Model
from django.utils import timezone
from django.utils.text import capfirst
from django.views.decorators.debug import sensitive_variables

from apps.sync import hooks
from apps.sync.records import entry_link, rows_of
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.clock import local_text
from shared.money import format_amount
from shared.privacy import PrivacyMode

EMPTY = "—"

type Links = dict[str, set[UUID]]  # record ids by kind
type FieldKey = tuple[str, str]  # its label, and "<model>.<column>" (a child group: its model)


class LinkNames(Protocol):
    """What the rows ask about the records a version names."""

    def name_of(self, column: Field[Any, Any], value: object) -> str: ...

    def row_of(self, column: Field[Any, Any], value: object) -> Mapping[str, Any] | None:
        """The linked record's row in its own table; None when it cannot be found."""
        ...


@dataclass(frozen=True)
class ComparisonRow:
    field: str
    here: str = dataclasses.field(repr=False)  # this machine, now
    there: str = dataclasses.field(repr=False)  # the other machine, or the backup
    differs: bool


@dataclass(frozen=True)
class ShownValue:
    text: str = dataclasses.field(repr=False)
    # Equal display names or minute-level dates can still identify different values.
    identity: str | tuple[tuple[str, ...], ...] = dataclasses.field(repr=False)


type Shown = dict[FieldKey, ShownValue]


def comparison_columns(model: type[Model], *, owner: str | None) -> list[Field[Any, Any]]:
    """The columns the page shows; `owner`: a child row's link to its own entry. An entry's kind
    never changes and stands above the rows; any other `kind` is the owner's own choice."""
    left_out = {"rev", "normalized", "sha256", "key"} | ({"kind"} if model is Entry else set())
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
    """The other records a version names, by kind."""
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
    return links


def name_fields(model: type[Model]) -> list[str]:
    """Where a record that is no entry has its name: the first of these that is not empty."""
    fields = {field.name for field in model._meta.concrete_fields}
    return [name for name in ("name", "name_vi", "code") if name in fields]


@sensitive_variables()
def names_here(kind: str, ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, str]:
    """The names of those of `ids` that are here, that the mode may name and that have one."""
    names: dict[UUID, str] = {}
    fields = name_fields(django_apps.get_model(kind))
    for chunk in batched(ids, 500, strict=False):
        if kind == vault.ENTRY_ENTITY:
            names |= vault.dedup_primary_names(chunk, mode=mode)
        elif fields:
            known = vault.records_apart_from_nsfw(kind, mode=mode).filter(pk__in=chunk)
            for pk, *found in known.order_by().values_list("pk", *fields):
                if any(found):
                    names[pk] = next(str(name) for name in found if name)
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
    if isinstance(value, datetime):
        return local_text(value, zone=timezone.get_current_timezone())
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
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
    with suppress(ValidationError):  # shown as it came
        value = column.to_python(value)
    identity = value.astimezone(UTC).isoformat() if isinstance(value, datetime) else str(value)
    path = hooks.path_to_currency(column.model._meta.label_lower, column.name)
    if path is not None and isinstance(value, int):
        return ShownValue(_amount_text(value, path, column.model, row, links=links), identity)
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


@sensitive_variables()
def shown(
    record: dict[str, Any] | None, *, links: LinkNames, in_order: Collection[str] = ()
) -> Shown:
    """A record as field → text: an entry's own and module fields, then one line per kind of
    child row. `in_order`: the kinds of child row whose order says something, and is kept."""
    if record is None:
        return {}
    if "entry" not in record:
        return _row_fields(record["model"], record["row"], links=links)
    found = _row_fields(vault.ENTRY_ENTITY, record["entry"], links=links)
    if record["module"] is not None:
        found |= _row_fields(record["module"]["model"], record["module"]["row"], links=links)
    for label, rows in sorted(record["children"].items()):
        child_fields = [_row_fields(label, row, links=links, child=True) for row in rows]
        lines = [
            " · ".join(f"{key[0]}: {value.text}" for key, value in fields.items())
            for fields in child_fields
        ]
        identity = [
            tuple(str(value.identity) for value in fields.values()) for fields in child_fields
        ]
        if label not in in_order:
            lines.sort()
            identity.sort()
        group = capfirst(str(django_apps.get_model(label)._meta.verbose_name_plural))
        found[group, label] = ShownValue(" | ".join(lines), tuple(identity))
    return found


# The stored number of a credit or an item, not its rank among those a mode sees: beside
# the ranks shown elsewhere it would tell that a hidden one stands before it.
STORED_PLACES = frozenset({"people.credit.position", "collection.collectionitem.position"})
_PLACE_DIFFERS = "(khác nhau)"


@sensitive_variables()
def comparison_rows(here: Shown, there: Shown, *, mode: PrivacyMode) -> list[ComparisonRow]:
    """One row per field. Without the PIN a stored place shows only that it differs, or a
    conflict in the order alone would offer two versions that look alike."""
    absent = ShownValue(EMPTY, "")
    rows = []
    for key in sorted(set(here) | set(there)):
        texts = here.get(key, absent).text, there.get(key, absent).text
        differs = here.get(key) != there.get(key)
        if mode is not PrivacyMode.PRIVATE and key[1] in STORED_PLACES:
            if not differs:
                continue
            texts = _PLACE_DIFFERS, _PLACE_DIFFERS
        rows.append(ComparisonRow(key[0], *texts, differs))
    return rows
