"""Records a delete cascades to or clears links on: ids and revs only, no field values.

Lives below `vault.services`, `vault.replica`, `vault.selectors` and `vault.internal` so
the outbox recorder, sync apply/resolve and the conflict page share one
batched reader without widening `vault.replica`'s allow-list.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import batched
from uuid import UUID

from django.apps import apps as django_apps
from django.db import models
from django.db.models import Q

from apps.vault.models import ENTRY_ENTITY, Entry

# Models that never travel, with the reason in the record table (tests/test_outbox_complete).
NOT_SYNCED = frozenset(
    {
        "assistant.chunk",
        "feed.fetchstate",
        "feed.item",
        "finance.mailreading",
        "knowledge.notelink",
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

_PARAM_BUDGET = 400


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


def entity_of_model(model: type[models.Model]) -> str:
    return ENTRY_ENTITY if issubclass(model, Entry) else model._meta.label_lower


@dataclass(frozen=True)
class Dependent:
    """A record that a delete of another record changed by the cascade alone, so no change
    of its own told the other machine: it was deleted with it (`gone_there`) or its link
    to it was set to null (an entry's child row deleted counts for that entry)."""

    entity: str
    entity_id: UUID
    rev: UUID
    gone_there: bool

    @staticmethod
    def as_took(items: Iterable[Dependent]) -> list[dict[str, str]]:
        """Format cascaded dependents as an outbox delete list: `[{entity, id, rev}]`."""
        return [
            {"entity": dep.entity, "id": str(dep.entity_id), "rev": str(dep.rev)}
            for dep in sorted(items, key=lambda dep: (dep.entity, str(dep.entity_id)))
        ]


def _cascade_edges() -> dict[str, dict[type[models.Model], list[str]]]:
    synced = synced_models()
    synced_set = set(synced)
    edges: dict[str, dict[type[models.Model], list[str]]] = {}
    for model in synced:
        if not has_rev(model):
            continue
        for column in model._meta.local_concrete_fields:
            related = column.related_model
            remote = column.remote_field
            if (
                not column.is_relation
                or not isinstance(related, type)
                or related not in synced_set
                or remote is None
                or getattr(remote, "parent_link", False)
                or getattr(remote, "on_delete", None) is not models.CASCADE
            ):
                continue
            target_entity = entity_of_model(related)
            edges.setdefault(target_entity, {}).setdefault(model, []).append(column.attname)
    return edges


def _cleared_edges() -> tuple[
    dict[str, dict[type[models.Model], list[str]]],
    dict[str, dict[type[models.Model], tuple[str, str, list[str]]]],
]:
    synced = synced_models()
    synced_set = set(synced)
    set_null: dict[str, dict[type[models.Model], list[str]]] = {}
    children: dict[str, dict[type[models.Model], tuple[str, str, list[str]]]] = {}
    for model in synced:
        child_link = None if has_rev(model) else entry_link(model)
        child_field = (
            next(f.name for f in model._meta.concrete_fields if f.attname == child_link)
            if child_link is not None
            else None
        )
        for column in model._meta.local_concrete_fields:
            related = column.related_model
            remote = column.remote_field
            if (
                not column.is_relation
                or not isinstance(related, type)
                or related not in synced_set
                or remote is None
                or getattr(remote, "parent_link", False)
                or column.attname == child_link
            ):
                continue
            on_delete = getattr(remote, "on_delete", None)
            if on_delete not in (models.CASCADE, models.SET_NULL):
                continue
            target_entity = entity_of_model(related)
            if child_link is not None and child_field is not None:
                entry = children.setdefault(target_entity, {}).setdefault(
                    model, (child_link, child_field, [])
                )
                entry[2].append(column.attname)
            elif on_delete is models.SET_NULL:
                set_null.setdefault(target_entity, {}).setdefault(model, []).append(column.attname)
    return set_null, children


def _query_ids(columns: list[str], ids: list[UUID]) -> Q:
    query = Q()
    for col in columns:
        query |= Q(**{f"{col}__in": ids})
    return query


def _collect_deleted(entity: str, entity_id: UUID) -> dict[tuple[str, UUID], Dependent]:
    """Batched BFS over CASCADE foreign keys between synced records; skips cleared links."""
    edges = _cascade_edges()
    root = (entity, entity_id)
    found: dict[tuple[str, UUID], Dependent] = {}
    frontier: dict[str, list[UUID]] = {entity: [entity_id]}
    while frontier:
        next_frontier: dict[str, list[UUID]] = {}
        for target_entity, target_ids in frontier.items():
            for model, cols in edges.get(target_entity, {}).items():
                source_entity = entity_of_model(model)
                chunk_size = max(1, _PARAM_BUDGET // len(cols))
                for chunk in batched(target_ids, chunk_size, strict=False):
                    rows = (
                        model._base_manager.filter(_query_ids(cols, list(chunk)))
                        .order_by()
                        .values_list("pk", "rev")
                    )
                    for pk, rev in rows:
                        key = (source_entity, pk)
                        if key == root or key in found:
                            continue
                        found[key] = Dependent(source_entity, pk, rev, gone_there=True)
                        next_frontier.setdefault(source_entity, []).append(pk)
        frontier = next_frontier
    return found


def deleted_dependents(entity: str, entity_id: UUID) -> list[Dependent]:
    """Records deleted with `(entity, entity_id)` by CASCADE alone, read in batches.

    Never reads links that are only emptied (SET_NULL or child rows such as EntryTag).
    """
    return list(_collect_deleted(entity, entity_id).values())


def dependents(entity: str, entity_id: UUID) -> list[Dependent]:
    """What a delete of this record changes through the cascade: both records deleted with
    it (`gone_there=True`) and records whose link to it is emptied (`gone_there=False`)."""
    root = (entity, entity_id)
    found = _collect_deleted(entity, entity_id)
    gone_by_entity: dict[str, list[UUID]] = {entity: [entity_id]}
    for dep in found.values():
        gone_by_entity.setdefault(dep.entity, []).append(dep.entity_id)

    set_null_edges, child_edges = _cleared_edges()
    for target_entity, target_ids in gone_by_entity.items():
        for model, cols in set_null_edges.get(target_entity, {}).items():
            source_entity = entity_of_model(model)
            chunk_size = max(1, _PARAM_BUDGET // len(cols))
            for chunk in batched(target_ids, chunk_size, strict=False):
                rows = (
                    model._base_manager.filter(_query_ids(cols, list(chunk)))
                    .order_by()
                    .values_list("pk", "rev")
                )
                for pk, rev in rows:
                    key = (source_entity, pk)
                    if key == root or key in found:
                        continue
                    found[key] = Dependent(source_entity, pk, rev, gone_there=False)
        for model, (child_link, child_field, cols) in child_edges.get(target_entity, {}).items():
            chunk_size = max(1, _PARAM_BUDGET // len(cols))
            for chunk in batched(target_ids, chunk_size, strict=False):
                rows = (
                    model._base_manager.filter(_query_ids(cols, list(chunk)))
                    .order_by()
                    .values_list(child_link, f"{child_field}__rev")
                )
                for owner_id, owner_rev in rows:
                    key = (ENTRY_ENTITY, owner_id)
                    if key == root or key in found:
                        continue
                    found[key] = Dependent(ENTRY_ENTITY, owner_id, owner_rev, gone_there=False)
    return list(found.values())
