"""Tags (docs/modules/vault.md → Slice 5)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import batched
from uuid import UUID

from django.db.models import Count, Exists, Func, IntegerField, OuterRef, Q, QuerySet, Subquery
from django.db.models.lookups import Exact

from apps.vault.models import (
    TAG_ENTITY,
    TAG_GROUP_ENTITY,
    Entry,
    EntryTag,
    SyncChange,
    Tag,
    TagGroup,
)
from apps.vault.selectors.visibility import NotFoundError, get_entry, visible, visible_children
from shared.ids import SEED_REV
from shared.privacy import PrivacyMode
from shared.text import normalize_name, vietnamese_sort_key


@dataclass(frozen=True)
class TagView:
    id: UUID
    name: str
    count: int  # entries visible in the mode (and the section) that have this tag


@dataclass(frozen=True)
class TagGroupView:
    id: UUID
    name: str
    single_choice: bool
    tags: list[TagView]


def _visible_tags(*, mode: PrivacyMode) -> QuerySet[Tag]:
    """The one place that decides which tags a mode may see.

    PRIVATE: every tag. PUBLIC: those on an entry it shows, and of the others those with a
    name from here (`_named_here`) that sit on no NSFW entry, in the trash or not: such a name
    alone could say what the entry is (docs/privacy.md → The rule). So a new tag does not seem
    lost here, and one the other machine made or renamed for an NSFW entry that still waits
    does not show. A tag brings the name of its group, so that one must be fit to show too.
    """
    if mode is PrivacyMode.PRIVATE:
        return Tag.objects.all()
    on_nsfw = EntryTag.objects.filter(entry__nsfw=True)
    return Tag.objects.filter(
        Q(pk__in=_visible_uses(mode=mode).values("tag_id"))
        | (
            _named_here(TAG_ENTITY)
            & ~Q(pk__in=on_nsfw.values("tag_id"))
            & Q(group__in=_groups_with_a_name_to_show(mode=mode).values("pk"))
        )
    )


def _groups_with_a_name_to_show(*, mode: PrivacyMode) -> QuerySet[TagGroup]:
    """Decided before the tags, which ask it: the groups with a tag on an entry the mode sees,
    and those with a name from here. `_visible_groups` leaves out those with hidden tags only."""
    return TagGroup.objects.filter(
        Q(pk__in=_visible_uses(mode=mode).values("tag__group_id")) | _named_here(TAG_GROUP_ENTITY)
    )


def _visible_uses(*, mode: PrivacyMode) -> QuerySet[EntryTag]:
    """The tags on entries the mode sees."""
    return visible_children(EntryTag.objects.all(), mode=mode)


def used_tags_or_groups(entity: str, ids: Collection[UUID], *, mode: PrivacyMode) -> set[UUID]:
    """Which of these tags (`TAG_ENTITY`) an entry the mode sees has, or which of these groups
    (`TAG_GROUP_ENTITY`) have such a tag. Narrower than `_visible_tags`: a tag no entry has may
    show by its name here, but that says nothing about a name another machine gave it."""
    field = {TAG_ENTITY: "tag_id", TAG_GROUP_ENTITY: "tag__group_id"}[entity]
    uses = _visible_uses(mode=mode).order_by()
    return {
        pk
        for chunk in batched(ids, 500, strict=False)
        for pk in uses.filter(**{f"{field}__in": chunk}).values_list(field, flat=True).distinct()
    }


def _named_here(entity: str) -> Q:
    """The tags or groups whose name is from here, not only the row: untouched built-in ones,
    and those this machine made (or built-in ones it renamed) when the change that gave them
    their present rev is its own too. Applying a received record writes no change, so a name the
    other machine gave is not from here until the owner takes it in a conflict or edits that row
    here: they have the name in front of them then."""
    changes = SyncChange.objects.filter(entity=entity).order_by()
    made = changes.filter(Q(base_rev__isnull=True) | Q(base_rev=SEED_REV))
    present = changes.filter(entity_id=OuterRef("pk"), rev=OuterRef("rev"))
    return Q(rev=SEED_REV) | (Q(pk__in=made.values("entity_id")) & Q(Exists(present)))


def _visible_groups(*, mode: PrivacyMode) -> QuerySet[TagGroup]:
    """PRIVATE: every group. PUBLIC: those with a name it may show that have a tag it may see
    or no tag at all."""
    if mode is PrivacyMode.PRIVATE:
        return TagGroup.objects.all()
    return _groups_with_a_name_to_show(mode=mode).filter(
        Q(pk__in=_visible_tags(mode=mode).values("group_id"))
        | ~Q(pk__in=Tag.objects.values("group_id"))
    )


def tag_rows(*, mode: PrivacyMode) -> QuerySet[Tag]:
    """The rows of the tags the mode may see, for the admin lists and pages."""
    return _visible_tags(mode=mode)


def group_rows(*, mode: PrivacyMode) -> QuerySet[TagGroup]:
    """The rows of the groups the mode may see, for the admin lists and pickers."""
    return _visible_groups(mode=mode)


def list_tag_groups(*, mode: PrivacyMode, only_nsfw: bool = False) -> list[TagGroupView]:
    """Groups the mode may see, in order, with their visible tags and visible counts;
    `only_nsfw` narrows the counts, not the tags."""
    visible_ids = visible(Entry.objects.all(), mode=mode, only_nsfw=only_nsfw).values("pk")
    tags = sorted(
        _visible_tags(mode=mode).annotate(
            visible_count=Count("entry_tags", filter=Q(entry_tags__entry__in=visible_ids))
        ),
        key=lambda tag: vietnamese_sort_key(tag.name),
    )
    by_group: dict[UUID, list[TagView]] = {}
    for tag in tags:
        by_group.setdefault(tag.group_id, []).append(TagView(tag.id, tag.name, tag.visible_count))
    ordered = sorted(
        _visible_groups(mode=mode), key=lambda g: (g.position, vietnamese_sort_key(g.name))
    )
    return [
        TagGroupView(group.id, group.name, group.single_choice, by_group.get(group.id, []))
        for group in ordered
    ]


def list_entry_tags(entry_id: UUID, *, mode: PrivacyMode) -> list[Tag]:
    """The entry's tags by group position, then in Vietnamese alphabet order."""
    entry = get_entry(entry_id, mode=mode)
    live = visible(Entry.objects.filter(pk=entry.pk), mode=mode).values("pk")
    tags = _visible_tags(mode=mode).filter(entry_tags__entry__in=live).select_related("group")
    return sorted(tags, key=lambda tag: (tag.group.position, vietnamese_sort_key(tag.name)))


def tags_by_entry(entries: QuerySet[Entry], *, mode: PrivacyMode) -> dict[UUID, list[str]]:
    """The tag names of each visible live entry in `entries`, in `list_entry_tags` order,
    in one query (for lists that show every row, such as an export)."""
    live = visible(Entry.objects.filter(pk__in=entries.values("pk")), mode=mode)
    links = EntryTag.objects.filter(
        entry__in=live.values("pk"), tag__in=_visible_tags(mode=mode)
    ).select_related("tag__group")
    found: dict[UUID, list[str]] = {}
    for link in sorted(
        links, key=lambda link: (link.tag.group.position, vietnamese_sort_key(link.tag.name))
    ):
        found.setdefault(link.entry_id, []).append(link.tag.name)
    return found


class TagNotFound(NotFoundError):
    """No tag with this id is visible in this mode (hidden and missing look alike)."""


def find_tags(text: str, *, mode: PrivacyMode) -> list[Tag]:
    """Exact tag across the groups this mode may see, in display order."""
    tags = _visible_tags(mode=mode).filter(normalized=normalize_name(text)).select_related("group")
    return sorted(tags, key=lambda tag: (tag.group.position, vietnamese_sort_key(tag.group.name)))


def get_tag(tag_id: UUID, *, mode: PrivacyMode) -> Tag:
    """A tag the mode may see (`_visible_tags`), so its name or existence never leaks."""
    tag = _visible_tags(mode=mode).select_related("group").filter(pk=tag_id).first()
    if tag is None:
        raise TagNotFound
    return tag


class GroupNotFound(NotFoundError):
    """No tag group with this id is visible in this mode (hidden and missing look alike)."""


def get_tag_group(group_id: UUID, *, mode: PrivacyMode) -> TagGroup:
    group = _visible_groups(mode=mode).filter(pk=group_id).first()
    if group is None:
        raise GroupNotFound
    return group


def _having_tags[M: Entry](
    entries: QuerySet[M], tag_ids: Sequence[UUID], *, mode: PrivacyMode
) -> QuerySet[M]:
    """Entries that have every tag (AND). A tag the mode may not see answers like an
    unknown one: no entries (one rule, `_visible_tags`).

    Private to the package: `mode` decides which tags count, it does not filter the
    entries; callers apply `visible` / `entry_rows` themselves."""
    wanted = list(dict.fromkeys(tag_ids))  # a repeated id adds no join
    if _visible_tags(mode=mode).filter(pk__in=wanted).count() < len(wanted):
        return entries.none()
    for tag_id in wanted:
        entries = entries.filter(tag_links__tag_id=tag_id)
    return entries


def _with_and_without_tags[M: Entry](
    entries: QuerySet[M],
    *,
    wanted: Collection[UUID],
    unwanted: Collection[UUID],
    mode: PrivacyMode,
) -> QuerySet[M]:
    """Entries that have every wanted tag and no unwanted one. A tag the mode may not see, on
    either side, leaves no entry: to pass over an unwanted one would show more than was asked.

    Asks nothing by itself: a list that counts many of these pays one query for each. Private to
    the package for the reason of `_having_tags`."""
    wanted, asked = set(wanted), {*wanted, *unwanted}
    if not asked:
        return entries
    seen = (
        _visible_tags(mode=mode)
        .filter(pk__in=asked)
        .order_by()
        # A plain function, not `Count`: one row for all of them, no GROUP BY.
        .annotate(seen=Func("pk", function="COUNT", output_field=IntegerField()))
        .values("seen")
    )
    entries = entries.filter(Exact(Subquery(seen), len(asked)))
    if wanted:
        having = (
            EntryTag.objects.filter(tag_id__in=wanted)
            .order_by()
            .values("entry_id")
            .annotate(found=Count("pk"))
            .filter(found=len(wanted))
        )
        entries = entries.filter(pk__in=having.values("entry_id"))
    if unwanted:
        links = EntryTag.objects.filter(tag_id__in=unwanted).order_by()
        entries = entries.exclude(pk__in=links.values("entry_id"))
    return entries
