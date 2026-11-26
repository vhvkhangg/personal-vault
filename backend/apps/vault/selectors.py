"""Reads for `vault`, and the visibility filter every module's selectors start from.

Every function takes the privacy mode keyword-only (docs/privacy.md → Where filtering
happens). Anything other than `PrivacyMode.PRIVATE` is treated as PUBLIC.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from django.apps import apps as django_apps
from django.db.models import Count, Model, OuterRef, Q, QuerySet, Subquery

from apps.vault import adapters
from apps.vault.models import (
    Country,
    Currency,
    Entry,
    EntryName,
    EntryTag,
    Language,
    ReferenceItem,
    Tag,
    TagGroup,
)
from apps.vault.sensitivity import public_entries, with_sensitivity
from shared.privacy import PrivacyMode
from shared.text import has_cjk, has_letter_or_digit, normalize_name, vietnamese_sort_key


class VaultError(Exception):
    """Base of `vault`'s domain errors."""


class EntryNotFound(VaultError):
    """No entry with this id is visible in this mode (missing and hidden look alike)."""

    def __init__(self) -> None:
        super().__init__("Entry not found.")


def _allowed[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Rows of `Entry` or a child model whose sensitivity this mode may see, live or not.

    Filters by entry id (child rows share their entry's id), so counts, pagination and
    aggregates on the result are filtered too.
    """
    if not issubclass(queryset.model, Entry):
        raise TypeError("visible()/in_trash() are for entries; use visible_children() for children")
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(pk__in=public_entries().values("pk"))


def visible[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Live entries (not in the trash) this mode may see: what every reader starts from."""
    return _allowed(queryset, mode=mode).filter(deleted_at__isnull=True)


def in_trash[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Entries in the trash this mode may see: the same sensitivity rule as `visible`."""
    return _allowed(queryset, mode=mode).filter(deleted_at__isnull=False)


def _allowed_children[M: Model](
    queryset: QuerySet[M], *, mode: PrivacyMode, owner: str
) -> QuerySet[M]:
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(**{f"{owner}__in": public_entries().values("pk")})


def visible_children[M: Model](
    queryset: QuerySet[M], *, mode: PrivacyMode, owner: str = "entry"
) -> QuerySet[M]:
    """Keep only child records (not entries themselves) whose owner entry is visible."""
    live = queryset.filter(**{f"{owner}__deleted_at__isnull": True})
    return _allowed_children(live, mode=mode, owner=owner)


PRIMARY_NAME = "pv_primary_name"  # annotation read by `schemas.EntryOut`


def _with_primary_name(queryset: QuerySet[Entry]) -> QuerySet[Entry]:
    primary = EntryName.objects.filter(entry=OuterRef("pk"), is_primary=True).values("text")
    return queryset.annotate(**{PRIMARY_NAME: Subquery(primary[:1])})


def list_entries(*, mode: PrivacyMode, tag_ids: Sequence[UUID] = ()) -> QuerySet[Entry]:
    """Entries visible in `mode`, newest first; with `tag_ids`, only entries having all."""
    entries = _having_tags(Entry.objects.order_by("-created_at", "-id"), tag_ids, mode=mode)
    return _with_primary_name(with_sensitivity(visible(entries, mode=mode)))


def _having_tags(
    entries: QuerySet[Entry], tag_ids: Sequence[UUID], *, mode: PrivacyMode
) -> QuerySet[Entry]:
    """Entries that have every tag (AND). A tag the mode may not see answers like an
    unknown one: no entries (one rule, `_visible_tags`)."""
    wanted = list(dict.fromkeys(tag_ids))  # a repeated id adds no join
    if _visible_tags(mode=mode).filter(pk__in=wanted).count() < len(wanted):
        return entries.none()
    for tag_id in wanted:
        entries = entries.filter(tag_links__tag_id=tag_id)
    return entries


def get_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    entries = visible(Entry.objects.filter(pk=entry_id), mode=mode)
    entry = _with_primary_name(with_sensitivity(entries)).first()
    if entry is None:
        raise EntryNotFound
    return entry


# --- trash (docs/modules/vault.md → Slice 6) ------------------------------------------


def list_trash(*, mode: PrivacyMode) -> QuerySet[Entry]:
    """Trashed entries visible in `mode`, newest deletion first."""
    entries = in_trash(Entry.objects.order_by("-deleted_at", "-id"), mode=mode)
    return _with_primary_name(with_sensitivity(entries))


def get_trashed_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    """A trashed entry; a live, hidden or missing one raises the same EntryNotFound."""
    entries = in_trash(Entry.objects.filter(pk=entry_id), mode=mode)
    entry = _with_primary_name(with_sensitivity(entries)).first()
    if entry is None:
        raise EntryNotFound
    return entry


# --- names and dedup (docs/modules/vault.md → Slice 4) -------------------------------

PRIVATE_EXACT_MESSAGE = "Đã có trong mục riêng tư"
PRIVATE_SIMILAR_MESSAGE = "Có thể trùng với một mục riêng tư"
MAX_SIMILAR = 5


@dataclass(frozen=True)
class NameMatch:
    entry_id: UUID
    kind: str
    name: str
    language: str
    in_trash: bool  # the owner may restore it instead of entering it again


@dataclass(frozen=True)
class Duplicates:
    exact: list[NameMatch] = field(default_factory=list)
    similar: list[NameMatch] = field(default_factory=list)
    # PUBLIC mode only: a match exists (of any kind), but only among hidden entries.
    private_exact: bool = False
    private_similar: bool = False

    @property
    def message(self) -> str | None:
        if self.private_exact:
            return PRIVATE_EXACT_MESSAGE
        if self.private_similar:
            return PRIVATE_SIMILAR_MESSAGE
        return None


def _match(name: EntryName) -> NameMatch:
    entry = name.entry
    return NameMatch(
        name.entry_id, entry.kind, name.text, name.language, entry.deleted_at is not None
    )


def _rank_key(query: str, name: EntryName) -> tuple[int, int, str]:
    """Score from the query and the name alone, never from other rows, so PRIVATE names
    cannot change which visible names are shown or their order."""
    if has_cjk(query):
        closeness = 0 if query in name.normalized else 1
    else:
        closeness = -len(set(query.split()) & set(name.normalized.split()))
    return closeness, abs(len(name.normalized) - len(query)), name.id.hex


def _dedup_scope(names: QuerySet[EntryName], *, mode: PrivacyMode) -> QuerySet[EntryName]:
    # Dedup reads live and trashed entries alike (owner, slice 6), with the same
    # sensitivity rule; only sensitivity, never the trash, makes a match "hidden".
    return _allowed_children(names, mode=mode, owner="entry")


def _has_hidden(names: QuerySet[EntryName], *, mode: PrivacyMode) -> bool:
    return names.exclude(pk__in=_dedup_scope(names, mode=mode).values("pk")).exists()


def find_duplicates(text: str, *, mode: PrivacyMode, kind: str | None) -> Duplicates:
    """Exact and similar names, limited to `kind` when given, filtered by `mode`.

    Candidates are filtered by visibility before they are ranked or cut, and ranking uses
    no statistics of other rows. In PUBLIC mode a match that exists only among hidden
    entries is a bare flag computed over every kind: no id, name, kind or count
    (docs/privacy.md → Dedup).
    """
    query = normalize_name(text)
    if not query:
        return Duplicates()
    every_kind = EntryName.objects.select_related("entry")
    scoped = every_kind.filter(entry__kind=kind) if kind is not None else every_kind

    exact_any = every_kind.filter(normalized=query)
    exact = list(_dedup_scope(scoped.filter(normalized=query), mode=mode).order_by("id"))

    found = adapters.substring_match(query) if has_cjk(query) else adapters.words_match(query)
    # An entry matched exactly is never a similar match, in the lists or in the flag.
    similar_any = every_kind.filter(id__in=found).exclude(entry__in=exact_any.values("entry"))
    candidates = _dedup_scope(scoped.filter(id__in=found).exclude(normalized=query), mode=mode)
    # One line per entry, best name first, and never an entry already matched exactly.
    seen = {name.entry_id for name in exact}
    similar: list[EntryName] = []
    for name in sorted(candidates, key=lambda name: _rank_key(query, name)):
        if name.entry_id not in seen and len(similar) < MAX_SIMILAR:
            seen.add(name.entry_id)
            similar.append(name)

    return Duplicates(
        exact=[_match(name) for name in exact],
        similar=[_match(name) for name in similar],
        private_exact=not exact and _has_hidden(exact_any, mode=mode),
        private_similar=not similar and _has_hidden(similar_any, mode=mode),
    )


def list_names(entry_id: UUID, *, mode: PrivacyMode) -> QuerySet[EntryName]:
    entry = get_entry(entry_id, mode=mode)
    return EntryName.objects.filter(entry=entry).order_by("-is_primary", "id")


def get_name(name_id: UUID, *, mode: PrivacyMode) -> EntryName:
    """A name whose entry is visible in `mode`; hidden and missing look alike."""
    name = visible_children(EntryName.objects.filter(pk=name_id), mode=mode).first()
    if name is None:
        raise EntryNotFound
    return name


# --- tags (docs/modules/vault.md → Slice 5) -------------------------------------------


@dataclass(frozen=True)
class TagView:
    id: UUID
    name: str
    count: int  # entries visible in the mode that have this tag


@dataclass(frozen=True)
class TagGroupView:
    id: UUID
    name: str
    single_choice: bool
    tags: list[TagView]


def _visible_tags(*, mode: PrivacyMode) -> QuerySet[Tag]:
    """The one place that decides which tags a mode may see.

    PRIVATE: every tag. PUBLIC: only tags a visible entry has, because a tag's name
    alone could say something private (derived-data rule, docs/privacy.md).
    """
    if mode is PrivacyMode.PRIVATE:
        return Tag.objects.all()
    visible_ids = visible(Entry.objects.all(), mode=mode).values("pk")
    return Tag.objects.filter(
        pk__in=EntryTag.objects.filter(entry__in=visible_ids).values("tag_id")
    )


def list_tag_groups(*, mode: PrivacyMode) -> list[TagGroupView]:
    """Groups in order, with the tags the mode may see and their visible counts.

    PRIVATE lists every group. PUBLIC lists only groups with a tag it may see: a group
    name can be private too (owner, 2026-11-25).
    """
    visible_ids = visible(Entry.objects.all(), mode=mode).values("pk")
    tags = (
        _visible_tags(mode=mode)
        .annotate(visible_count=Count("entry_tags", filter=Q(entry_tags__entry__in=visible_ids)))
        .order_by("name")
    )
    by_group: dict[UUID, list[TagView]] = {}
    for tag in tags:
        by_group.setdefault(tag.group_id, []).append(TagView(tag.id, tag.name, tag.visible_count))
    groups = TagGroup.objects.all()
    if mode is not PrivacyMode.PRIVATE:
        groups = groups.filter(pk__in={tag.group_id for tag in tags})
    return [
        TagGroupView(group.id, group.name, group.single_choice, by_group.get(group.id, []))
        for group in groups
    ]


def list_entry_tags(entry_id: UUID, *, mode: PrivacyMode) -> QuerySet[Tag]:
    entry = get_entry(entry_id, mode=mode)
    tags = _visible_tags(mode=mode).filter(entry_tags__entry=entry)
    return tags.order_by("group__position", "name")


class TagNotFound(VaultError):
    """No tag with this id is visible in this mode (hidden and missing look alike)."""

    def __init__(self) -> None:
        super().__init__("Tag not found.")


def get_tag(tag_id: UUID, *, mode: PrivacyMode) -> Tag:
    """A tag the mode may see (`_visible_tags`), so its name or existence never leaks."""
    tag = _visible_tags(mode=mode).select_related("group").filter(pk=tag_id).first()
    if tag is None:
        raise TagNotFound
    return tag


# --- search (docs/modules/vault.md → Slice 7) -----------------------------------------

GLOBAL_SEARCH_MAX = 50
MODULE_SEARCH_MAX = 100


@dataclass(frozen=True)
class SearchGroup:
    module: str  # app label, e.g. "fiction"
    label: str  # the module's display name
    items: list[Entry]

    @property
    def count(self) -> int:
        return len(self.items)


@dataclass(frozen=True)
class GlobalResults:
    groups: list[SearchGroup]
    more: bool  # more matches exist (among entries this mode may see) than were kept


@dataclass(frozen=True)
class SearchPage:
    items: list[Entry]
    count: int  # results kept, at most MODULE_SEARCH_MAX
    more: bool


def _covers(query: str, name: str) -> bool:
    """Does this one name hold the whole query (last word possibly unfinished)?"""
    if has_cjk(query):
        return query in name
    *words, last = query.split()
    tokens = name.split()
    return all(word in tokens for word in words) and any(t.startswith(last) for t in tokens)


def _search_rank(
    query: str, names: list[str], updated_at: datetime, entry_id: UUID
) -> tuple[int, float, str]:
    """From the query and the entry's own names and time only, never from other rows."""
    if query in names:
        tier = 0
    elif any(_covers(query, name) for name in names):
        tier = 1
    else:
        tier = 2
    return tier, -updated_at.timestamp(), entry_id.hex


def _search_ranked_ids(
    text: str, *, mode: PrivacyMode, tag_ids: Sequence[UUID], module: str | None
) -> list[UUID]:
    """Ids of every visible match, best first. Filtered (mode, live, module, tags) before
    anything is ranked or cut, so hidden entries change neither the results nor their
    order. Ranks from light rows (id, time, names) read with subqueries, so a short query
    matching many entries never loads them whole or hits SQLite's parameter limit."""
    query = normalize_name(text)
    if not has_letter_or_digit(query):
        return []
    if has_cjk(query):
        matched = adapters.document_substring_match(query)
    else:
        matched = adapters.document_words_match(query)
    entries = Entry.objects.filter(pk__in=matched)
    if module is not None:
        entries = entries.filter(kind__startswith=f"{module}.")
    entries = _having_tags(visible(entries, mode=mode), tag_ids, mode=mode)
    names: dict[UUID, list[str]] = {}
    rows = EntryName.objects.filter(entry__in=entries.values("pk"))
    for entry_id, normalized in rows.values_list("entry_id", "normalized"):
        names.setdefault(entry_id, []).append(normalized)
    keys = {
        entry_id: _search_rank(query, names.get(entry_id, []), updated_at, entry_id)
        for entry_id, updated_at in entries.values_list("pk", "updated_at")
    }
    return sorted(keys, key=keys.__getitem__)


def _load_in_order(entry_ids: list[UUID], *, mode: PrivacyMode) -> list[Entry]:
    """The kept entries (at most a cap's worth), with the fields `EntryOut` reads.

    Filtered again: ranking and loading are two statements in autocommit, and an entry
    made PRIVATE, trashed or purged in between (another tab, sync) must simply drop out.
    """
    entries = visible(Entry.objects.filter(pk__in=entry_ids), mode=mode)
    by_id = {entry.pk: entry for entry in _with_primary_name(with_sensitivity(entries))}
    return [by_id[entry_id] for entry_id in entry_ids if entry_id in by_id]


def _module_of(entry: Entry) -> str:
    return entry.kind.partition(".")[0]


def _module_label(module: str) -> str:
    try:
        return str(django_apps.get_app_config(module).verbose_name)
    except LookupError:  # a kind with no installed app (tests, or newer synced data)
        return module


def search_global(text: str, *, mode: PrivacyMode, tag_ids: Sequence[UUID]) -> GlobalResults:
    """The best 50 over every module, grouped by module in the order of each group's
    best result (docs/modules/vault.md → Slice 7)."""
    ranked = _search_ranked_ids(text, mode=mode, tag_ids=tag_ids, module=None)
    by_module: dict[str, list[Entry]] = {}
    for entry in _load_in_order(ranked[:GLOBAL_SEARCH_MAX], mode=mode):
        by_module.setdefault(_module_of(entry), []).append(entry)
    groups = [SearchGroup(m, _module_label(m), items) for m, items in by_module.items()]
    return GlobalResults(groups=groups, more=len(ranked) > GLOBAL_SEARCH_MAX)


def search_module(
    text: str,
    *,
    mode: PrivacyMode,
    module: str,
    tag_ids: Sequence[UUID],
    limit: int,
    offset: int = 0,
) -> SearchPage:
    """One page of the best 100 results within one module."""
    ranked = _search_ranked_ids(text, mode=mode, tag_ids=tag_ids, module=module)
    kept = ranked[:MODULE_SEARCH_MAX]
    return SearchPage(
        items=_load_in_order(kept[offset : offset + limit], mode=mode),
        count=len(kept),
        more=len(ranked) > MODULE_SEARCH_MAX,
    )


# --- reference data (docs/modules/vault.md → Slice 8) ---------------------------------


class ReferenceList(StrEnum):
    COUNTRY = "countries"
    LANGUAGE = "languages"
    CURRENCY = "currencies"


REFERENCE_MODELS: dict[ReferenceList, type[ReferenceItem]] = {
    ReferenceList.COUNTRY: Country,
    ReferenceList.LANGUAGE: Language,
    ReferenceList.CURRENCY: Currency,
}


def list_reference(kind: ReferenceList, *, mode: PrivacyMode) -> list[ReferenceItem]:
    """Every row of one list: "thường dùng" first, then Vietnamese alphabet order.

    The rows are public standards, the same in both modes. `mode` is taken like in every
    selector, so owner-added rows (Phase 6, owner data) can be filtered here later
    without changing a caller.
    """
    rows = REFERENCE_MODELS[kind]._default_manager.all()
    return sorted(rows, key=lambda row: (not row.common, vietnamese_sort_key(row.name_vi)))


def get_reference(kind: ReferenceList, item_id: UUID, *, mode: PrivacyMode) -> ReferenceItem:
    item = REFERENCE_MODELS[kind]._default_manager.filter(pk=item_id).first()
    if item is None:
        raise ReferenceNotFound
    return item


class ReferenceNotFound(VaultError):
    """No row with this id in that list."""

    def __init__(self) -> None:
        super().__init__("Not found.")
