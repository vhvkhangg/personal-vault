"""Reads that see every row, PRIVATE and trashed (docs/privacy.md → Sync, backup and
indexing).

The import allow-list in `pyproject.toml` permits `vault.indexing`, `vault.replica`,
`sync.records`, and sync tests. Sync uses these records for sealed bundles and the
PRIVATE-only conflict page. Backup seals a consistent database file copy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db import models
from django.db.models import OuterRef, QuerySet, Subquery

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

# Models that never travel, with the reason in the record table (tests/test_outbox_complete).
NOT_SYNCED = frozenset(
    {
        "assistant.chunk",
        "feed.fetchstate",
        "feed.item",
        "location.province",
        "location.ward",
        "reader.page",
        "reader.pageheading",
        "reader.pagelink",
        "users.user",
        "vault.syncchange",
        "sync.machine",
        "sync.outgoingbundle",
        "sync.receivedbundle",
        "sync.seenbundle",
        "sync.syncproblem",
        "sync.conflict",
        "sync.tombstone",
        "sync.appliedchange",
        "sync.giveup",
    }
)


def has_rev(model: type[models.Model]) -> bool:
    return any(field.name == "rev" for field in model._meta.concrete_fields)


def entry_link(model: type[models.Model]) -> str | None:
    """The column naming the entry a child row belongs to (its first link to an entry)."""
    for field in model._meta.concrete_fields:
        related = field.related_model
        if field.many_to_one and isinstance(related, type) and issubclass(related, Entry):
            return field.attname
    return None


def synced_models() -> list[type[models.Model]]:
    return [
        m
        for m in django_apps.get_models()
        if m.__module__.startswith("apps.") and m._meta.label_lower not in NOT_SYNCED
    ]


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
    return {
        "entry": entry,
        "module": None if module is None else {"model": entry["kind"], "row": module},
        "children": {label: rows for label, rows in children.items() if rows},
    }


def record_of(entity: str, entity_id: Any, shapes: RecordShapes) -> dict[str, Any] | None:
    """A record's full state now (PRIVATE and trashed too), or None when it is gone."""
    if entity == ENTRY_ENTITY:
        return _entry_record(entity_id, shapes)
    row = read_row(django_apps.get_model(entity), entity_id)
    return None if row is None else {"model": entity, "row": row}


def unsent_changes() -> QuerySet[SyncChange]:
    """Not evaluated here: the push reads it inside the transaction that reads the records."""
    return SyncChange.objects.filter(sent_at__isnull=True).order_by("id")


def outbox_history(entity: str, entity_id: UUID) -> QuerySet[SyncChange]:
    """Newest first, so a resend can identify the last local tombstone."""
    return SyncChange.objects.filter(entity=entity, entity_id=entity_id).order_by("-id")


TOMBSTONE = SyncOperation.TOMBSTONE
