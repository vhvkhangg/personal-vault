"""Tags (docs/modules/vault.md → Slice 5)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db.models import Count, Q, QuerySet

from apps.vault.models import Entry, EntryTag, Tag, TagGroup
from apps.vault.selectors.visibility import NotFoundError, get_entry, visible, visible_children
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

    PRIVATE: every tag. PUBLIC: all but those that sit only on NSFW entries, in the trash
    or not, because such a name alone could say what they are (docs/privacy.md → The
    rule). A tag used nowhere shows, so a new tag does not seem lost.
    """
    if mode is PrivacyMode.PRIVATE:
        return Tag.objects.all()
    shown = visible_children(EntryTag.objects.all(), mode=mode)
    on_nsfw = EntryTag.objects.filter(entry__nsfw=True)
    return Tag.objects.filter(
        Q(pk__in=shown.values("tag_id")) | ~Q(pk__in=on_nsfw.values("tag_id"))
    )


def _visible_groups(*, mode: PrivacyMode) -> QuerySet[TagGroup]:
    """PRIVATE: every group. PUBLIC: all but those that have tags and none it may see."""
    if mode is PrivacyMode.PRIVATE:
        return TagGroup.objects.all()
    return TagGroup.objects.filter(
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
