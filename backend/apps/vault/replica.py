"""The write side of the sync scope (docs/modules/sync.md → Slice 4): a record received
from the other machine is checked against this app's models and written as stored.

Only the sync apply, resolve and lost-bundle services may import it (an import-linter
allow-list). The receiver checks the cross-record rules that modules register in
`vault.record_checks`. A refusal is a clash. It saves rows as stored
(`save_base(raw=True)`, as Django's `loaddata` does) and keeps the search index in step.
Received writes through this module skip the outbox; sync records outbox rows separately
when required.

Everything here works by the record table's rules (`vault.internal`): an entry is its
`Entry` row, its kind's module row and its children; any other synced record is its own
row. No feature app is imported.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models import ProtectedError, RestrictedError
from django.views.decorators.debug import sensitive_variables

from apps.vault import adapters, indexing, internal, record_checks, record_hides, sensitivity
from apps.vault.models import ENTRY_ENTITY as ENTRY_ENTITY
from apps.vault.models import Entry, EntryName, SyncChange, SyncOperation
from shared.privacy import Sensitivity

TAG_ENTITY = "vault.tag"

# The models a record is made of, worked out once per bundle.
Shapes = internal.RecordShapes


def current_shapes() -> Shapes:
    return internal.RecordShapes.now()


class RefusedRecord(Exception):
    """The record does not fit this app's models: the whole bundle is refused. The
    message is fixed: never a value."""


@dataclass(frozen=True)
class Link:
    """A row this record points at: it must exist once the bundle is applied."""

    entity: str  # the record type that holds the row (`vault.entry` for any entry row)
    model: type[models.Model]
    pk: Any


@dataclass(frozen=True)
class Prepared:
    """A record checked and turned into unsaved model instances, ready to write."""

    entity: str
    entity_id: UUID
    rows: list[models.Model]  # in write order: entry, module row; or the record's row
    children: dict[type[models.Model], tuple[str, list[models.Model]]] = field(
        default_factory=dict
    )  # child model → (its entry column, its rows)
    links: frozenset[Link] = frozenset()
    # Columns the sender's (older) app does not have, per model: a row already here keeps
    # its own values for them; a new row takes the field's default.
    missing: dict[type[models.Model], frozenset[str]] = field(default_factory=dict)


def _model_of(label: object) -> type[models.Model]:
    if not isinstance(label, str):
        raise RefusedRecord
    try:
        model = django_apps.get_model(label)
    except LookupError, ValueError:
        raise RefusedRecord from None
    if model._meta.label_lower != label or model not in internal.synced_models():
        raise RefusedRecord
    return model


def record_model(entity: str) -> type[models.Model]:
    """The model a record type is stored in, or RefusedRecord: `vault.entry`, or a
    synced model with its own rev that is neither an entry nor a child."""
    if entity == ENTRY_ENTITY:
        return Entry
    model = _model_of(entity)
    if issubclass(model, Entry) or not internal.has_rev(model):
        raise RefusedRecord
    return model


@sensitive_variables()
def _instance(model: type[models.Model], row: object) -> models.Model:
    """One row as an unsaved instance of `model`: its own columns only, each parsed and
    validated by its field (links are checked separately, against the whole bundle)."""
    if not isinstance(row, dict) or not set(row) <= internal.columns(model):
        raise RefusedRecord
    values = {}
    for column in model._meta.local_concrete_fields:
        if column.attname in row:  # a column missing because the sender is older: default
            try:
                values[column.attname] = column.to_python(row[column.attname])
            except ValidationError, TypeError, ValueError:
                raise RefusedRecord from None
    instance = model(**values)
    local = {f.name for f in model._meta.local_concrete_fields}
    skip = [f.name for f in model._meta.fields if f.name not in local or f.is_relation]
    try:
        instance.clean_fields(exclude=skip)
        for constraint in model._meta.constraints:  # the row's own checks (ranges…)
            if isinstance(constraint, models.CheckConstraint):
                constraint.validate(model, instance, exclude=set(skip))
    except ValidationError, TypeError, ValueError:
        raise RefusedRecord from None
    return instance


def _missing(model: type[models.Model], row: dict[str, Any]) -> frozenset[str]:
    return frozenset(internal.columns(model) - set(row))


def _entity_of_model(model: type[models.Model]) -> str:
    return ENTRY_ENTITY if issubclass(model, Entry) else model._meta.label_lower


def _links_of(instance: models.Model) -> set[Link]:
    found = set()
    for column in instance._meta.local_concrete_fields:
        related = column.related_model
        if not column.is_relation or not isinstance(related, type):
            continue
        if getattr(column.remote_field, "parent_link", False):
            continue  # a module row's link to its own entry row
        value = getattr(instance, column.attname)
        if value is not None:
            found.add(Link(_entity_of_model(related), related, value))
    return found


@sensitive_variables()
def _prepare_entry(entity_id: UUID, rev: UUID, record: dict[str, Any], shapes: Shapes) -> Prepared:
    if set(record) != {"entry", "module", "children"}:
        raise RefusedRecord
    entry = _instance(Entry, record["entry"])
    if entry.pk != entity_id or entry.rev != rev:  # type: ignore[attr-defined]
        raise RefusedRecord
    rows: list[models.Model] = [entry]
    raw_rows: list[dict[str, Any]] = [record["entry"]]
    module_model = shapes.modules.get(entry.kind)  # type: ignore[attr-defined]
    module = record["module"]
    if module_model is None:
        if module is not None:
            raise RefusedRecord
    else:
        if not isinstance(module, dict) or module.get("model") != entry.kind:  # type: ignore[attr-defined]
            raise RefusedRecord
        row = _instance(module_model, module.get("row"))
        if row.pk != entity_id:
            raise RefusedRecord
        rows.append(row)
        raw_rows.append(module["row"])
    children = record["children"]
    allowed = {m._meta.label_lower: (m, link) for m, link in shapes.children}
    if not isinstance(children, dict) or not set(children) <= set(allowed):
        raise RefusedRecord
    prepared_children: dict[type[models.Model], tuple[str, list[models.Model]]] = {}
    for model, link in shapes.children:
        child_rows = children.get(model._meta.label_lower, [])
        if not isinstance(child_rows, list):
            raise RefusedRecord
        instances = [_instance(model, r) for r in child_rows]
        if any(getattr(i, link) != entity_id for i in instances):
            raise RefusedRecord  # a child names another entry
        prepared_children[model] = (link, instances)
    links = set().union(*(_links_of(r) for r in rows))
    for _, instances in prepared_children.values():
        links |= set().union(*(_links_of(i) for i in instances))
    links = {link for link in links if not (link.entity == ENTRY_ENTITY and link.pk == entity_id)}
    missing = {type(r): _missing(type(r), raw) for r, raw in zip(rows, raw_rows, strict=True)}
    for model, _ in shapes.children:
        for raw in children.get(model._meta.label_lower, []):
            missing[model] = _missing(model, raw)
    return Prepared(ENTRY_ENTITY, entity_id, rows, prepared_children, frozenset(links), missing)


@sensitive_variables()
def prepare_received(
    entity: str,
    entity_id: UUID,
    rev: UUID,
    record: object,
    shapes: Shapes,
) -> Prepared:
    """Check a received record and turn it into rows, or RefusedRecord."""
    if not isinstance(record, dict):
        raise RefusedRecord
    if entity == ENTRY_ENTITY:
        return _prepare_entry(entity_id, rev, record, shapes)
    model = record_model(entity)
    if set(record) != {"model", "row"} or record["model"] != entity:
        raise RefusedRecord
    row = _instance(model, record["row"])
    if row.pk != entity_id or row.rev != rev:  # type: ignore[attr-defined]
        raise RefusedRecord
    return Prepared(
        entity, entity_id, [row], links=frozenset(_links_of(row)),
        missing={model: _missing(model, record["row"])},
    )  # fmt: skip


def local_rev(entity: str, entity_id: UUID) -> tuple[bool, UUID | None]:
    """(present, rev): the record's rev here; for a record deleted here, the rev of its
    last tombstone in the outbox; (False, None) for one never seen."""
    model = record_model(entity)
    rev = model._base_manager.filter(pk=entity_id).values_list("rev", flat=True).first()
    if rev is not None:
        return True, rev
    last = (
        SyncChange.objects.filter(
            entity=entity, entity_id=entity_id, operation=SyncOperation.TOMBSTONE
        )
        .order_by("-id")
        .values_list("rev", flat=True)
        .first()
    )
    return False, last


def outbox_ancestors(entity: str, entity_id: UUID, *, rev: UUID) -> set[UUID]:
    """Follow this machine's revisions backwards from `rev`."""
    parents: dict[UUID, UUID] = {}
    for revision, base in SyncChange.objects.filter(entity=entity, entity_id=entity_id).values_list(
        "rev", "base_rev"
    ):
        if base is not None:
            parents[revision] = base
    ancestors: set[UUID] = set()
    current = rev
    while (parent := parents.get(current)) is not None and parent not in ancestors:
        ancestors.add(parent)
        current = parent
    return ancestors


def delete_not_sent(entity: str, entity_id: UUID) -> bool:
    """Whether this machine deleted the record and that delete has not travelled yet."""
    return SyncChange.objects.filter(
        entity=entity, entity_id=entity_id, operation=SyncOperation.TOMBSTONE,
        sent_at__isnull=True,
    ).exists()  # fmt: skip


def link_exists(link: Link) -> bool:
    return link.model._base_manager.filter(pk=link.pk).exists()


def _keep_local(instance: models.Model, missing: frozenset[str]) -> bool:
    """Fill the columns the sender lacks from the row already here; whether it is here."""
    model = type(instance)
    if not missing:
        return model._base_manager.filter(pk=instance.pk).exists()
    local = model._base_manager.filter(pk=instance.pk).values(*sorted(missing)).first()
    for column, value in (local or {}).items():
        setattr(instance, column, value)
    return local is not None


@sensitive_variables()
def write_received(prepared: Prepared) -> None:
    """Write a record as received: its rows, and an entry's children made equal to it."""
    empty: frozenset[str] = frozenset()
    entry = (
        prepared.rows[0]
        if prepared.entity == ENTRY_ENTITY and isinstance(prepared.rows[0], Entry)
        else None
    )
    for row in prepared.rows:
        present = _keep_local(row, prepared.missing.get(type(row), empty))
        if entry is not None and row is not entry and isinstance(row, Entry):
            # Expose incoming base Entry fields (such as deleted_at) to module record checks.
            for col in Entry._meta.local_concrete_fields:
                setattr(row, col.attname, getattr(entry, col.attname))
        record_checks.check_received(row)
        row.save_base(raw=True, force_insert=not present, force_update=present)
    for model, (link, rows) in prepared.children.items():
        for row in rows:
            _keep_local(row, prepared.missing.get(model, empty))
        # Replaced whole: no row points at a child, and re-inserting avoids passing
        # through a state that breaks a rule (two primary names for a moment).
        model._base_manager.filter(**{link: prepared.entity_id}).delete()
        for row in rows:
            row.save_base(raw=True, force_insert=True)
            if isinstance(row, EntryName):  # the name index is kept by hand, as add_name does
                adapters.index_name(row.pk.hex, row.normalized)
    if prepared.entity == ENTRY_ENTITY:
        indexing.index_entry(prepared.entity_id)
    elif prepared.entity == TAG_ENTITY:
        indexing.reindex_tag(prepared.entity_id)


class _TrialDone(Exception):
    """Ends a trial write: its savepoint is rolled back."""

    def __init__(self, result: Sensitivity) -> None:
        self.result = result


@sensitive_variables()
def _sensitivity_there(prepared: Prepared) -> Sensitivity | None:
    """The other machine's version's effective sensitivity, judged on its own rows (a
    person's role is in its module row): written for a moment, read, then undone.
    None means the trial write failed."""
    try:
        with transaction.atomic():
            write_received(prepared)
            trial = Entry._base_manager.get(pk=prepared.entity_id)
            raise _TrialDone(sensitivity.effective_sensitivity(trial))
    except _TrialDone as done:
        return done.result
    except IntegrityError, ProtectedError, RestrictedError:
        return None


@sensitive_variables()
def hide_as_there(prepared: Prepared) -> bool:
    """A hide wins at once (owner, 2026-12-01): when the other machine's version of an
    entry or registered record waiting in a conflict is private and this machine's is not,
    this machine takes that hide straight away with its rev unchanged so the conflict
    still waits. Nothing is ever made more visible here. Whether it hid."""
    nsfw = received_hide(prepared)
    return nsfw is not None and apply_hide(prepared.entity_id, nsfw=nsfw, entity=prepared.entity)


def is_hideable(entity: str) -> bool:
    """Whether a record type has its own visibility rule (an entry or registered private flag)."""
    return entity == ENTRY_ENTITY or record_hides.hide_for(entity) is not None


def received_hide(prepared: Prepared) -> bool | None:
    """NSFW flag for a received private record, failing closed on an entry trial-write error."""
    row = prepared.rows[0]
    if isinstance(row, Entry):
        return row.nsfw if _sensitivity_there(prepared) != Sensitivity.PUBLIC else None
    spec = record_hides.hide_for(prepared.entity)
    return False if spec is not None and spec.is_private(row) else None


@sensitive_variables()
def confirmed_received_hide(prepared: Prepared) -> bool | None:
    """A hide proven by the incoming fields or a successful trial write."""
    row = prepared.rows[0]
    if isinstance(row, Entry):
        if row.nsfw or row.sensitivity_override == Sensitivity.PRIVATE:
            return row.nsfw
        return False if _sensitivity_there(prepared) == Sensitivity.PRIVATE else None
    spec = record_hides.hide_for(prepared.entity)
    return False if spec is not None and spec.is_private(row) else None


def apply_hide(entity_id: UUID, *, nsfw: bool, entity: str = ENTRY_ENTITY) -> bool:
    if entity != ENTRY_ENTITY:
        spec = record_hides.hide_for(entity)
        return False if spec is None else spec.hide_here(entity_id)
    here = Entry._base_manager.filter(pk=entity_id).first()
    if here is None:
        return False
    already_hidden = here.nsfw or (
        not nsfw and sensitivity.effective_sensitivity(here) == Sensitivity.PRIVATE
    )
    if already_hidden:
        return False  # already hidden here
    stamp_pending_hide(here.pk, nsfw=nsfw)
    return True


def stamp_pending_hide(entity_id: UUID, *, nsfw: bool, entity: str = ENTRY_ENTITY) -> None:
    """Enforce a saved hide even if an entry is currently PRIVATE by module default."""
    if entity != ENTRY_ENTITY:
        spec = record_hides.hide_for(entity)
        if spec is not None:
            spec.hide_here(entity_id)
        return
    rows = Entry._base_manager.filter(pk=entity_id, nsfw=False)
    if nsfw:
        rows.update(nsfw=True)
    else:
        rows.exclude(sensitivity_override=Sensitivity.PRIVATE).update(
            sensitivity_override=Sensitivity.PRIVATE
        )
    indexing.index_entry(entity_id)


def restamp(entity: str, entity_id: UUID, *, rev: UUID) -> None:
    """A new rev on a record kept as it is here (a conflict resolved by keeping it)."""
    record_model(entity)._base_manager.filter(pk=entity_id).update(rev=rev)


@sensitive_variables()
def write_chosen(prepared: Prepared, *, rev: UUID, hidden_here: bool = False) -> None:
    """The other machine's version, chosen by the owner, written as received with a new
    rev. Resolving never un-hides (owner, 2026-12-02): a record hidden here (or deleted
    here, `hidden_here=True`) stays hidden. Flags on registered types are set before
    writing so row constraints (such as `media_primary_not_private` and `media_one_primary`)
    hold."""
    prepared.rows[0].rev = rev  # type: ignore[attr-defined]
    if prepared.entity == ENTRY_ENTITY:
        here = Entry._base_manager.filter(pk=prepared.entity_id).first()
        private_here = (
            here is not None and sensitivity.effective_sensitivity(here) == Sensitivity.PRIVATE
        )
        if here is not None and here.nsfw:
            prepared.rows[0].nsfw = True  # type: ignore[attr-defined]
        write_received(prepared)
        if hidden_here or (private_here and not (here is not None and here.nsfw)):
            hide_entry(ENTRY_ENTITY, prepared.entity_id)
        return
    spec = record_hides.hide_for(prepared.entity)
    if spec is not None:
        here_row = record_model(prepared.entity)._base_manager.filter(pk=prepared.entity_id).first()
        if hidden_here or (here_row is not None and spec.is_private(here_row)):
            spec.mark_row_private(prepared.rows[0])
    write_received(prepared)


def hide_entry(entity: str, entity_id: UUID) -> None:
    """Fail closed: an entry or registered record not private now is hidden (used when a
    version's sensitivity is unknown, as for a version deleted on one machine). Other
    records have no sensitivity of their own."""
    if entity != ENTRY_ENTITY:
        spec = record_hides.hide_for(entity)
        if spec is not None:
            spec.hide_here(entity_id)
        return
    entry = Entry._base_manager.filter(pk=entity_id).first()
    if entry is not None and sensitivity.effective_sensitivity(entry) != Sensitivity.PRIVATE:
        Entry._base_manager.filter(pk=entity_id).update(sensitivity_override=Sensitivity.PRIVATE)
        indexing.index_entry(entity_id)


def _columns_naming(instance: models.Model, gone: frozenset[Link]) -> list[Any]:
    """The link columns of a row that name one of `gone`."""
    return [
        column
        for column in instance._meta.local_concrete_fields
        if column.is_relation
        and isinstance(column.related_model, type)
        and not getattr(column.remote_field, "parent_link", False)
        and Link(
            _entity_of_model(column.related_model),
            column.related_model,
            getattr(instance, column.attname),
        )
        in gone
    ]


def _cut(instance: models.Model, gone: frozenset[Link]) -> bool:
    """Set to null the row's links to `gone` (SET_NULL); False when one of them would
    delete the row with it (CASCADE, PROTECT…)."""
    for column in _columns_naming(instance, gone):
        if column.remote_field.on_delete is not models.SET_NULL:
            return False
        setattr(instance, column.attname, None)
    return True


@sensitive_variables()
def without_links(prepared: Prepared, gone: frozenset[Link]) -> Prepared | None:
    """The record as the other machine will have it once this machine's deletion of the
    records in `gone` reaches it: a child row naming one is dropped and a nullable link set
    to null, as that delete's cascade does there. None when the record itself would go with
    it (a link that deletes it)."""
    if not all(_cut(row, gone) for row in prepared.rows):
        return None
    children: dict[type[models.Model], tuple[str, list[models.Model]]] = {}
    for model, (link, rows) in prepared.children.items():
        children[model] = (link, [row for row in rows if _cut(row, gone)])
    links: set[Link] = set()
    for row in [*prepared.rows, *(r for _, rows in children.values() for r in rows)]:
        links |= _links_of(row)
    links = {
        link for link in links
        if not (link.entity == prepared.entity and link.pk == prepared.entity_id)
    }  # fmt: skip
    return replace(prepared, children=children, links=frozenset(links))


@dataclass(frozen=True)
class Dependent:
    """A record that a delete of another record changed by the cascade alone, so no change
    of its own told the other machine: it was deleted with it (`gone_there`) or its link
    to it was set to null (an entry's child row deleted counts for that entry)."""

    entity: str
    entity_id: UUID
    rev: UUID
    gone_there: bool


def _target(entity: str) -> type[models.Model]:
    return Entry if entity == ENTRY_ENTITY else record_model(entity)


def _dependent_of(model: type[models.Model], column: Any, row: models.Model,
                  child_link: str | None) -> Dependent | None:  # fmt: skip
    if child_link is not None:  # a child row of another entry: that entry travels again
        owner = Entry._base_manager.get(pk=getattr(row, child_link))
        return Dependent(ENTRY_ENTITY, owner.pk, owner.rev, gone_there=False)
    on_delete = column.remote_field.on_delete
    if on_delete not in (models.CASCADE, models.SET_NULL):
        return None  # PROTECT/RESTRICT: no such row could exist where it was deleted
    return Dependent(_entity_of_model(model), row.pk, row.rev,  # type: ignore[attr-defined]
                     gone_there=on_delete is models.CASCADE)  # fmt: skip


def dependents(entity: str, entity_id: UUID) -> list[Dependent]:
    """What a delete of this record changed through the cascade on the machine that
    deleted it, read here (where it was not deleted): sent again when the record comes
    back there, so both machines agree (docs/modules/sync.md → Slice 5)."""
    found: dict[tuple[str, UUID], Dependent] = {}
    _collect(entity, entity_id, found, root=(entity, entity_id))
    return list(found.values())


def _collect(
    entity: str,
    entity_id: UUID,
    found: dict[tuple[str, UUID], Dependent],
    *,
    root: tuple[str, UUID],
) -> None:
    target = _target(entity)
    for model in internal.synced_models():
        child_link = None if internal.has_rev(model) else internal.entry_link(model)
        for column in model._meta.local_concrete_fields:
            related = column.related_model
            if (
                not column.is_relation
                or not isinstance(related, type)
                or not issubclass(related, target)
                or getattr(column.remote_field, "parent_link", False)
                or column.attname == child_link  # the record's own children travel with it
            ):
                continue
            for row in model._base_manager.filter(**{column.attname: entity_id}):
                dependent = _dependent_of(model, column, row, child_link)
                key = None if dependent is None else (dependent.entity, dependent.entity_id)
                if dependent is None or key is None or key in found or key == root:
                    continue
                found[key] = dependent
                if dependent.gone_there:  # what went with it went with its own links too
                    _collect(dependent.entity, dependent.entity_id, found, root=root)


def delete_received(entity: str, entity_id: UUID) -> None:
    """Delete a record with the same cascade as a local delete (its children and links
    go with it on both machines)."""
    model = record_model(entity)
    if entity == ENTRY_ENTITY:
        kind = Entry._base_manager.filter(pk=entity_id).values_list("kind", flat=True).first()
        if kind:
            module_model = current_shapes().modules.get(kind)
            if module_model is not None:
                record_checks.check_received_delete(module_model, entity_id)
    reindex: Iterable[UUID] = ()
    if entity == TAG_ENTITY:
        reindex = internal.entry_ids_with_tag(entity_id)
    model._base_manager.filter(pk=entity_id).delete()
    for entry_id in reindex:
        indexing.index_entry(entry_id)
