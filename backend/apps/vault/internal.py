"""Reads that see every row, PRIVATE and trashed (docs/privacy.md → Sync, backup and
indexing).

The import allow-list in `pyproject.toml` permits `vault.indexing`, `vault.replica`,
`sync.records`, and sync tests. Sync uses these records for sealed bundles and for the
conflicts, which its selectors hide without the PIN when one touches an NSFW entry. Backup
seals a consistent database file copy.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db import models
from django.db.models import OuterRef, QuerySet, Subquery

from apps.vault.dependents import (
    NOT_SYNCED as NOT_SYNCED,
)
from apps.vault.dependents import (
    entry_link as entry_link,
)
from apps.vault.dependents import (
    has_rev as has_rev,
)
from apps.vault.dependents import (
    synced_models as synced_models,
)
from apps.vault.models import (
    ENTRY_ENTITY as ENTRY_ENTITY,  # re-exported for sync.records
)
from apps.vault.models import (
    Entry,
    EntryName,
    EntryTag,
    SyncChange,
    SyncOperation,
    Tag,
    WorkArc,
)


def entry_or_none(entry_id: UUID) -> Entry | None:
    primary = EntryName.objects.filter(entry=OuterRef("pk"), is_primary=True).values("text")
    return Entry.objects.filter(pk=entry_id).annotate(index_title=Subquery(primary[:1])).first()


def every_entry_id() -> list[UUID]:
    return list(Entry.objects.order_by("pk").values_list("pk", flat=True))


def normalized_names_of(entry_id: UUID) -> list[str]:
    """Primary name first, then the others in the order they were added."""
    names = EntryName.objects.filter(entry_id=entry_id).order_by("-is_primary", "id")
    return list(names.values_list("normalized", flat=True))


def names_of(entry_id: UUID) -> list[str]:
    names = EntryName.objects.filter(entry_id=entry_id).order_by("-is_primary", "id")
    return list(names.values_list("text", flat=True))


def arc_texts_of(entry_id: UUID) -> list[str]:
    texts: list[str] = []
    for name, summary in (
        WorkArc.objects.filter(entry_id=entry_id).order_by("id").values_list("name", "summary")
    ):
        for text in (name, summary):
            if text:
                texts.append(text)
    return texts


def tag_names_of(entry_id: UUID) -> list[str]:
    tags = Tag.objects.filter(entry_tags__entry_id=entry_id).order_by("name")
    return list(tags.values_list("name", flat=True))


def entry_ids_with_tag(tag_id: UUID) -> list[UUID]:
    return list(EntryTag.objects.filter(tag_id=tag_id).values_list("entry_id", flat=True))


# --- the sync read scope (docs/modules/sync.md → Slices 1-2) ---------------------------
# Every column of every synced model, by the record table's rules, so no column can be
# forgotten and a module added later is carried with no code here: an entry's row, its
# kind's module row and its children (rows linking to an entry, without a `rev`); any
# other model with a `rev` as its own record. Models are reached through Django's app
# registry: `vault` imports no other app.


@dataclass(frozen=True)
class RecordShapes:
    """The models a record is read from, worked out once per read."""

    modules: dict[str, type[models.Model]]  # entry kind → its module model
    children: list[tuple[type[models.Model], str]]  # child model and its entry column

    @classmethod
    def now(cls) -> RecordShapes:
        synced = synced_models()
        return cls(
            modules={
                m._meta.label_lower: m for m in synced if issubclass(m, Entry) and m is not Entry
            },
            children=[
                (m, link)
                for m in synced
                if not issubclass(m, Entry) and not has_rev(m)
                if (link := entry_link(m)) is not None
            ],
        )


def columns(model: type[models.Model]) -> set[str]:
    return {field.attname for field in model._meta.local_concrete_fields}


def read_row(model: type[models.Model], pk: Any) -> dict[str, Any] | None:
    """Every column of one row, as stored: no visibility filter."""
    found: dict[str, Any] | None = (
        model._base_manager.filter(pk=pk).values(*sorted(columns(model))).first()
    )
    return found


def read_rows(model: type[models.Model], pks: Iterable[Any]) -> dict[Any, dict[str, Any]]:
    """Batch-read rows of a non-entry synced model by primary key."""
    found: dict[Any, dict[str, Any]] = {}
    pk_name = model._meta.pk.attname
    cols = sorted(columns(model))
    for chunk in batched(pks, 500, strict=False):
        for row in model._base_manager.filter(pk__in=chunk).order_by().values(*cols):
            found[row[pk_name]] = row
    return found


def _entry_record(entry_id: Any, shapes: RecordShapes) -> dict[str, Any] | None:
    entry = read_row(Entry, entry_id)
    if entry is None:
        return None
    module_model = shapes.modules.get(entry["kind"])
    module = None if module_model is None else read_row(module_model, entry_id)
    children = {
        model._meta.label_lower: list(
            model._base_manager.filter(**{link: entry_id})
            .order_by("pk")
            .values(*sorted(columns(model)))
        )
        for model, link in shapes.children
    }
    return _joined(entry, module, {label: rows for label, rows in children.items() if rows})


def _joined(
    entry: dict[str, Any],
    module: dict[str, Any] | None,
    children: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    return {
        "entry": entry,
        "module": None if module is None else {"model": entry["kind"], "row": module},
        "children": children,
    }


def record_of(entity: str, entity_id: Any, shapes: RecordShapes) -> dict[str, Any] | None:
    """A record's full state now (PRIVATE and trashed too), or None when it is gone."""
    if entity == ENTRY_ENTITY:
        return _entry_record(entity_id, shapes)
    row = read_row(django_apps.get_model(entity), entity_id)
    return None if row is None else {"model": entity, "row": row}


def record_models() -> dict[str, type[models.Model]]:
    """The table that says which records of each kind there are."""
    others = [m for m in synced_models() if has_rev(m) and not issubclass(m, Entry)]
    return {ENTRY_ENTITY: Entry} | {m._meta.label_lower: m for m in others}


def every_record(shapes: RecordShapes) -> Iterator[tuple[str, UUID, dict[str, Any]]]:
    """Every record as `record_of` gives it, with its kind and id: one query for each table,
    however many records there are. The queries read one state only inside a transaction."""
    modules = {
        kind: {row[model._meta.pk.attname]: row for row in _every_row(model)}
        for kind, model in shapes.modules.items()
    }
    children: dict[UUID, dict[str, list[dict[str, Any]]]] = {}
    for model, link in shapes.children:
        for row in _every_row(model):
            of_entry = children.setdefault(row[link], {})
            of_entry.setdefault(model._meta.label_lower, []).append(row)
    for entry in _every_row(Entry):
        module = modules.get(entry["kind"], {}).get(entry["id"])
        yield ENTRY_ENTITY, entry["id"], _joined(entry, module, children.get(entry["id"], {}))
    for entity, model in record_models().items():
        if entity != ENTRY_ENTITY:
            for row in _every_row(model):
                yield entity, row[model._meta.pk.attname], {"model": entity, "row": row}


def _every_row(model: type[models.Model]) -> Iterator[dict[str, Any]]:
    rows: QuerySet[Any, dict[str, Any]] = model._base_manager.order_by("pk").values(
        *sorted(columns(model))
    )
    return rows.iterator()


def unsent_changes() -> QuerySet[SyncChange]:
    """Not evaluated here: the push reads it inside the transaction that reads the records."""
    return SyncChange.objects.filter(sent_at__isnull=True).order_by("id")


def outbox_history(entity: str, entity_id: UUID) -> QuerySet[SyncChange]:
    """Newest first, so a resend can identify the last local tombstone."""
    return SyncChange.objects.filter(entity=entity, entity_id=entity_id).order_by("-id")


def outbox_revs_of(entity: str, entity_ids: Iterable[UUID]) -> dict[UUID, set[UUID]]:
    """Every revision known in the outbox for each of `entity_ids`, read in batches."""
    found: dict[UUID, set[UUID]] = {}
    for chunk in batched(entity_ids, 500, strict=False):
        rows = SyncChange.objects.filter(entity=entity, entity_id__in=chunk).values_list(
            "entity_id", "base_rev", "rev"
        )
        for record_id, base_rev, rev in rows:
            revs = found.setdefault(record_id, set())
            revs.add(rev)
            if base_rev is not None:
                revs.add(base_rev)
    return found


@dataclass(frozen=True, slots=True)
class OutboxTombstone:
    """One tombstone row in this machine's outbox, as plain data."""

    entity: str
    entity_id: UUID
    rev: UUID
    sent_at: datetime | None
    bundle: int | None
    took: Any


def outbox_tombstones() -> list[OutboxTombstone]:
    """Every tombstone in this machine's outbox (sent or not), as plain rows."""
    return [
        OutboxTombstone(entity, entity_id, rev, sent_at, bundle, took)
        for entity, entity_id, rev, sent_at, bundle, took in SyncChange.objects.filter(
            operation=SyncOperation.TOMBSTONE
        ).values_list("entity", "entity_id", "rev", "sent_at", "bundle", "took")
    ]


TOMBSTONE = SyncOperation.TOMBSTONE
