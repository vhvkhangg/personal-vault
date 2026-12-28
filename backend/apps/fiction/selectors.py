"""Reads for stories and chapters (docs/modules/fiction.md, docs/modules/work-parts.md).

Stories go through `vault.selectors.entry_rows` and chapters through `visible_children`,
which apply the visibility filter."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from uuid import UUID

from django.db.models import Case, Count, IntegerField, OuterRef, Q, QuerySet, Subquery, Value, When

from apps.fiction.models import Chapter, ChapterKind, Fiction
from apps.people import selectors as people
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode
from shared.work_place import PLACE_NUMBER_MAX, Place, PlaceKind, place_order

CHAPTER_STORY_NAME = "pv_story_name"
_CHAPTER_ORDER_FIELDS = ("_volumeless_extra", "volume", "kind", "number", "id")
_HAS_NOTE_CONTENT = Q(marked=True) | ~Q(title="") | ~Q(note="") | ~Q(summary="")


class ChapterNotFound(vault.NotFoundError):
    """No chapter with this id whose story is visible and live in this mode."""


def list_fiction(
    *,
    mode: PrivacyMode,
    status: str | None = None,
    format: str | None = None,
    country_id: UUID | None = None,
    person_id: UUID | None = None,
    tag_ids: Sequence[UUID] = (),
    only_nsfw: bool = False,
) -> QuerySet[Fiction]:
    """Visible live stories, newest first, narrowed by the filters that are given."""
    stories = Fiction.objects.order_by("-created_at", "-id")
    if status is not None:
        stories = stories.filter(status=status)
    if format is not None:
        stories = stories.filter(format=format)
    if country_id is not None:
        stories = stories.filter(country_id=country_id)
    if person_id is not None:  # through the credits this mode sees
        stories = stories.filter(pk__in=people.credited_work_ids(person_id, mode=mode))
    return vault.entry_rows(stories, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)


def get_fiction(entry_id: UUID, *, mode: PrivacyMode) -> Fiction:
    story = vault.entry_rows(Fiction.objects.filter(pk=entry_id), mode=mode).first()
    if story is None:
        raise vault.EntryNotFound
    return story


def _in_chapter_order(queryset: QuerySet[Chapter], *leading: str) -> QuerySet[Chapter]:
    """Match `shared.work_place.place_order`: by volume, chapters then side stories,
    volumeless side stories last."""
    return queryset.annotate(
        _volumeless_extra=Case(
            When(volume=0, kind=ChapterKind.EXTRA, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        )
    ).order_by(*leading, *_CHAPTER_ORDER_FIELDS)


def _with_story_name(queryset: QuerySet[Chapter], *, mode: PrivacyMode) -> QuerySet[Chapter]:
    story = vault.entry_rows(Entry.objects.filter(pk=OuterRef("story")), mode=mode)
    return queryset.annotate(**{CHAPTER_STORY_NAME: Subquery(story.values(vault.PRIMARY_NAME)[:1])})


def _visible_chapters(story_id: UUID, *, mode: PrivacyMode) -> QuerySet[Chapter]:
    if not vault.visible(Fiction.objects.filter(pk=story_id), mode=mode).exists():
        raise vault.EntryNotFound
    return vault.visible_children(
        Chapter.objects.filter(story_id=story_id), mode=mode, owner="story"
    )


def list_chapters(story_id: UUID, *, mode: PrivacyMode) -> QuerySet[Chapter]:
    """Recorded chapters of a visible live story in order; hidden and trashed stories
    answer like missing ones."""
    return _in_chapter_order(_visible_chapters(story_id, mode=mode))


def chapter_counts(story_id: UUID, *, mode: PrivacyMode) -> tuple[int, int]:
    """`(rows, noted)` for a visible live story: every recorded row, and those with a
    name, mark, note or summary."""
    counts = _visible_chapters(story_id, mode=mode).aggregate(
        rows=Count("id"),
        noted=Count("id", filter=_HAS_NOTE_CONTENT),
    )
    return counts["rows"], counts["noted"]


def list_chapter_rows(*, mode: PrivacyMode) -> QuerySet[Chapter]:
    """Every chapter of every visible live story with its story's primary name (admin)."""
    rows = vault.visible_children(Chapter.objects.select_related("story"), mode=mode, owner="story")
    return _in_chapter_order(_with_story_name(rows, mode=mode), CHAPTER_STORY_NAME)


def get_chapter(chapter_id: UUID, *, mode: PrivacyMode) -> Chapter:
    rows = vault.visible_children(
        Chapter.objects.select_related("story").filter(pk=chapter_id), mode=mode, owner="story"
    )
    chapter = _with_story_name(rows, mode=mode).first()
    if chapter is None:
        raise ChapterNotFound
    return chapter


def marked_chapters(story_id: UUID, *, mode: PrivacyMode) -> list[Chapter]:
    """Marked chapters of a visible live story in chapter order."""
    return list(list_chapters(story_id, mode=mode).filter(marked=True))


def chapter_choices(story_id: UUID, *, mode: PrivacyMode) -> list[Place]:
    """The worked-out list of places for a visible live story: generated chapters from
    `volume_chapters` or `chapter_count`, merged with all `Chapter` rows without doubles."""
    story = get_fiction(story_id, mode=mode)
    volumes = story.volume_list
    rows = {
        Place(volume, PlaceKind(kind), number)
        for volume, kind, number in list_chapters(story_id, mode=mode).values_list(
            "volume", "kind", "number"
        )
    }
    if volumes:
        generated = [
            Place(vol, PlaceKind.CHAPTER, Decimal(n))
            for vol, count in enumerate(volumes, start=1)
            for n in range(1, count + 1)
        ]
    elif story.chapter_count:
        generated = [
            Place(0, PlaceKind.CHAPTER, Decimal(n)) for n in range(1, story.chapter_count + 1)
        ]
    else:
        generated = []
    if not rows:
        return generated
    if not generated:
        return sorted(rows, key=place_order)
    extra_rows = rows.difference(generated)
    if not extra_rows:
        return generated
    return sorted([*generated, *extra_rows], key=place_order)


def next_place(
    choices: Sequence[Place],
    current: Place | None,
    *,
    chapter_count: int | None,
    volumes: Sequence[int] = (),
) -> Place | None:
    """The next place after `current`, or None at the end of a known list.

    Where the count is unknown (no count, or a volume of 0), chapters advance by whole
    numbers with any recorded rows between them. Side stories come from rows only; after
    a typed side story with no row when the count is unknown, advance by whole number.
    """
    unknown_count = not volumes and not chapter_count
    unknown_groups = {index for index, count in enumerate(volumes, start=1) if count == 0}
    cur_key = None if current is None else place_order(current)
    candidates: list[Place] = []

    if current is None:
        if choices:
            candidates.append(choices[0])
    else:
        for place in choices:
            if cur_key is not None and place_order(place) > cur_key:
                candidates.append(place)
                break

    if unknown_count:
        if current is None:
            candidates.append(Place(0, PlaceKind.CHAPTER, Decimal(1)))
        elif current.kind is PlaceKind.CHAPTER:
            next_num = int(current.number) + 1
            if next_num <= PLACE_NUMBER_MAX:
                candidates.append(Place(current.group, PlaceKind.CHAPTER, Decimal(next_num)))
    else:
        for group in sorted(unknown_groups):
            if current is not None and current.group == group and current.kind is PlaceKind.CHAPTER:
                next_num = int(current.number) + 1
                if next_num <= PLACE_NUMBER_MAX:
                    candidates.append(Place(group, PlaceKind.CHAPTER, Decimal(next_num)))
            else:
                first = Place(group, PlaceKind.CHAPTER, Decimal(1))
                if cur_key is None or place_order(first) > cur_key:
                    candidates.append(first)
                    break

    if candidates:
        return min(candidates, key=place_order)

    if (
        current is not None
        and current.kind is PlaceKind.EXTRA
        and (unknown_count or bool(unknown_groups))
        and current not in choices
    ):
        next_num = int(current.number) + 1
        if next_num <= PLACE_NUMBER_MAX:
            return Place(current.group, PlaceKind.EXTRA, Decimal(next_num))
    return None
