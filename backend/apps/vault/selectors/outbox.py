"""Reads of the outbox (docs/modules/sync.md → Slice 1), and the rule that says which synced
records touch an NSFW entry. A change names records by id only, but those ids include NSFW
ones: without the PIN every such change is left out."""

from __future__ import annotations

from collections.abc import Mapping
from itertools import batched
from typing import Any
from uuid import UUID

from django.apps import apps as django_apps
from django.db.models import F, Model, Q, QuerySet, UniqueConstraint, Value
from django.db.models.lookups import Exact
from django.views.decorators.debug import sensitive_variables

from apps.vault.dependents import Dependent as Dependent
from apps.vault.dependents import deleted_dependents as _deleted_dependents
from apps.vault.dependents import dependents as _dependents
from apps.vault.dependents import entity_of_model, has_rev, synced_models
from apps.vault.models import ENTRY_ENTITY as ENTRY_ENTITY
from apps.vault.models import TAG_ENTITY as TAG_ENTITY
from apps.vault.models import TAG_GROUP_ENTITY as TAG_GROUP_ENTITY
from apps.vault.models import Entry, SyncChange, Tag, TagGroup
from apps.vault.selectors.tags import group_rows, tag_rows
from apps.vault.selectors.visibility import _allowed, _allowed_children
from shared.privacy import PrivacyMode

RECORD_LABELS = {
    ENTRY_ENTITY: "Bản ghi chính", TAG_GROUP_ENTITY: "Nhóm tag", TAG_ENTITY: "Tag",
    "vault.country": "Quốc gia", "vault.language": "Ngôn ngữ", "vault.currency": "Tiền tệ",
    "vault.workarc": "Giai đoạn",
    "fiction.chapter": "Chương", "film.episode": "Tập",
    "people.platform": "Nền tảng",
    "people.credit": "Người tham gia", "finance.category": "Danh mục",
    "finance.ledgerentry": "Giao dịch", "finance.walletcheck": "Lần đối chiếu",
    "finance.budget": "Ngân sách",
    "finance.recurring": "Khoản lặp lại", "finance.recurringturn": "Lần đến hạn",
    "finance.bankmail": "Thư ngân hàng",
    "collection.collectionitem": "Mục trong bộ sưu tập",
    "media.media": "Ảnh",
}  # fmt: skip


def record_label(entity: str) -> str:
    """Display a sync entity without exposing its internal name."""
    return RECORD_LABELS.get(entity, "Bản ghi khác")


def _links_to_entries(model: type[Model]) -> list[str]:
    """The fields of the model's own table that name another entry (never its parent link)."""
    return [
        field.name
        for field in model._meta.local_concrete_fields
        if not field.primary_key
        and isinstance(field.related_model, type)
        and issubclass(field.related_model, Entry)
    ]


def _entries_apart_from_nsfw(*, mode: PrivacyMode) -> QuerySet[Any]:
    """Entries, in the trash or not, without the mark and with no link to an entry that has
    it. A child row names no entry but its owner, so only the modules' own links count."""
    if mode is PrivacyMode.PRIVATE:
        return Entry.objects.all()
    shown: QuerySet[Any] = _allowed(Entry.objects.all(), mode=mode)
    for model in synced_models():
        if not issubclass(model, Entry):
            continue
        rows = model._base_manager.all()
        for link in _links_to_entries(model):
            allowed = _allowed_children(rows, mode=mode, owner=link)
            shown = shown.exclude(pk__in=rows.exclude(pk__in=allowed.values("pk")).values("pk"))
    return shown


def records_apart_from_nsfw(entity: str, *, mode: PrivacyMode) -> QuerySet[Any]:
    """The records of one kind that are here and that the mode may name: with the PIN all,
    without it those that are no NSFW entry and neither belong nor link to one. The outbox
    and the conflicts both ask here. An unknown kind raises LookupError."""
    if entity == ENTRY_ENTITY:
        return _entries_apart_from_nsfw(mode=mode)
    model = django_apps.get_model(entity)
    if model is Tag:
        return tag_rows(mode=mode)
    if model is TagGroup:
        return group_rows(mode=mode)
    rows: QuerySet[Any] = model._base_manager.all()
    for link in _links_to_entries(model):
        rows = _allowed_children(rows, mode=mode, owner=link)
    return rows


def list_changes(*, mode: PrivacyMode) -> QuerySet[SyncChange]:
    """The changes, newest first. Without the PIN, only those of a record that is here and
    touches no NSFW entry: of a record that is gone nobody can tell (fail closed)."""
    changes = SyncChange.objects.order_by("-id")
    if mode is PrivacyMode.PRIVATE:
        return changes
    shown = Q(pk__in=[])
    for entity in sorted({entity_of_model(model) for model in synced_models() if has_rev(model)}):
        records = records_apart_from_nsfw(entity, mode=mode)
        shown |= Q(entity=entity, entity_id__in=records.order_by().values("pk"))
    return changes.filter(shown)


def _hidden_rows(model: type[Model], *, mode: PrivacyMode) -> QuerySet[Any]:
    """The rows of a model whose page the mode cannot open: of a module, the NSFW entries;
    of any other, what `records_apart_from_nsfw` leaves out."""
    rows: QuerySet[Any] = model._base_manager.all()
    if issubclass(model, Entry):
        return rows.exclude(pk__in=_allowed(rows, mode=mode).values("pk"))
    seen = records_apart_from_nsfw(model._meta.label_lower, mode=mode)
    return rows.exclude(pk__in=seen.order_by().values("pk"))


def _unique_keys(model: type[Model]) -> list[tuple[list[Any], Q]]:
    """The rules no two rows of the model's own table may break: the expressions that must
    differ, and the rows each rule is for."""
    keys: list[tuple[list[Any], Q]] = [
        ([F(field.name)], Q())
        for field in model._meta.local_concrete_fields
        if field.unique and not field.primary_key
    ]
    for rule in model._meta.constraints:
        if isinstance(rule, UniqueConstraint):
            parts = list(rule.expressions) or [F(name) for name in rule.fields]
            keys.append((parts, rule.condition or Q()))
    return keys


@sensitive_variables()
def has_key_of_a_hidden_record(
    entity: str, row: Mapping[str, Any], *, pk: UUID, mode: PrivacyMode
) -> bool:
    """Whether a row as sync sends it (the values of one table) could not be stored beside a
    record that the mode hides: the same tag name in one group, the same account id on one
    platform, a second "Chính tôi". `pk` is the row's own id. A value that cannot be read
    raises ValidationError, an unknown kind LookupError."""
    model = django_apps.get_model(entity)
    values = {  # an absent value (NULL) equals nothing, as in the database's own rule
        F(field.name): Value(field.to_python(row.get(field.attname)), field)
        for field in model._meta.local_concrete_fields
    }
    return any(
        _hidden_rows(model, mode=mode)
        .exclude(pk=pk)
        .filter(condition, *(Exact(part, part.replace_expressions(values)) for part in parts))
        .exists()
        for parts, condition in _unique_keys(model)
    )


def deleted_dependents(entity: str, entity_id: UUID, *, mode: PrivacyMode) -> list[Dependent]:
    """Records that deleting `(entity, entity_id)` would remove by cascade; without the PIN
    only those that touch no NSFW entry."""
    return _apart(_deleted_dependents(entity, entity_id), mode=mode)


def dependents(entity: str, entity_id: UUID, *, mode: PrivacyMode) -> list[Dependent]:
    """Records that deleting `(entity, entity_id)` would change: those removed with it and
    those whose link to it is emptied; without the PIN only those that touch no NSFW entry."""
    return _apart(_dependents(entity, entity_id), mode=mode)


def _apart(found: list[Dependent], *, mode: PrivacyMode) -> list[Dependent]:
    if mode is PrivacyMode.PRIVATE:
        return found
    by_entity: dict[str, list[UUID]] = {}
    for dep in found:
        by_entity.setdefault(dep.entity, []).append(dep.entity_id)
    shown: set[tuple[str, UUID]] = set()
    for kind, ids in by_entity.items():
        records = records_apart_from_nsfw(kind, mode=mode)
        for chunk in batched(ids, 500, strict=False):
            pks = records.filter(pk__in=chunk).order_by().values_list("pk", flat=True)
            shown.update((kind, pk) for pk in pks)
    return [dep for dep in found if (dep.entity, dep.entity_id) in shown]
