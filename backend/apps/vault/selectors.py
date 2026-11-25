"""Reads for `vault`, and the visibility filter every module's selectors start from.

Every function takes the privacy mode keyword-only (docs/privacy.md → Where filtering
happens). Anything other than `PrivacyMode.PRIVATE` is treated as PUBLIC.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from django.db.models import Count, Model, OuterRef, Q, QuerySet, Subquery

from apps.vault import adapters
from apps.vault.models import Entry, EntryName, EntryTag, Tag, TagGroup
from apps.vault.sensitivity import public_entries, with_sensitivity
from shared.privacy import PrivacyMode
from shared.text import has_cjk, normalize_name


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
    entries = Entry.objects.order_by("-created_at", "-id")
    wanted = list(dict.fromkeys(tag_ids))  # a repeated id adds no join
    if _visible_tags(mode=mode).filter(pk__in=wanted).count() < len(wanted):
        entries = entries.none()  # a hidden tag answers like an unknown one, by one rule
    for tag_id in wanted:
        entries = entries.filter(tag_links__tag_id=tag_id)
    return _with_primary_name(with_sensitivity(visible(entries, mode=mode)))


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
