"""AI summary adapter for stories (`fiction.fiction`, docs/modules/work-parts.md)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from apps.fiction import selectors, services
from apps.fiction.models import Fiction
from apps.people import selectors as people
from apps.portability.summaries.works import (
    MAX_PROMPT_PARTS,
    InvalidPartRange,
    ParsedPart,
    PartLine,
    PromptScope,
    StoredPart,
    StoredWork,
    TooManyPromptParts,
    WorkText,
    WorkWords,
    build_meta_line,
)
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode
from shared.work_place import (
    STORY_RANGE,
    Place,
    PlaceKind,
    format_decimal,
    place_order,
    read_place,
    show_place,
)

_DEFAULT_BATCH = 20
_VOLUME_STAGE_EXAMPLE = "quyển 1, chương 1 - 20"
_MISSING_VOLUME_TEMPLATE = (
    "Dòng {line}: truyện đang chia quyển, ghi cả quyển, ví dụ “### Quyển 3, chương 2”."
)


def _place_key(place: Place) -> str:
    return f"{place.group}:{place.kind.value}:{format_decimal(place.number)}"


def _parse_key(key: str) -> Place:
    group_s, kind_s, number_s = key.split(":", 2)
    return Place(int(group_s), PlaceKind(kind_s), Decimal(number_s))


def _parse_story_place(text: str) -> tuple[str, str]:
    place = read_place(text)
    return _place_key(place), show_place(place)


def _looks_like_story_part(text: str) -> bool:
    if not any(ch.isalpha() for ch in text):
        return False
    try:
        read_place(text)
    except ValueError:
        return False
    return True


STORY_WORDS = WorkWords(
    work_word="truyện",
    part_word="chương",
    parts_label="Từng chương",
    whole_label="Cả truyện",
    parts_section="Từng chương",
    stage_example_range="chương 1 - 20",
    range_error=(
        "Từ và Đến ghi như 1 và 20, hoặc Quyển 3 chương 1 và Quyển 3 chương 15; "
        "chỗ đầu không sau chỗ cuối."
    ),
    too_many_parts_error="Chọn từ 1 đến 200 chương một lần.",
    bad_part_line_example="“### Chương 12: Tên” hoặc “### Ngoại truyện 1”",
    bad_stage_line_example="“### Đại hội tông môn (chương 40 - 62)”",
    range_help=(
        "Chương dài khoảng 10.000 từ thì nên 10 chương một lần; "
        "chương ngắn khoảng 1.000 từ thì 50 cũng được."
    ),
    range_style=STORY_RANGE,
    parse_part_place=_parse_story_place,
    looks_like_part=_looks_like_story_part,
)


def _default_scope_and_range(
    story: Fiction, choices: list[Place], summarized: set[Place]
) -> tuple[PromptScope, tuple[str, str] | None]:
    volumes = story.volume_list
    open_groups = (
        {0}
        if not volumes and not story.chapter_count
        else {index for index, count in enumerate(volumes, start=1) if count == 0}
    )
    if open_groups:
        generated = [
            Place(group, PlaceKind.CHAPTER, Decimal(n))
            for group in sorted(open_groups)
            for n in range(1, sum(1 for p in summarized if p.group == group) + _DEFAULT_BATCH + 2)
        ]
        places = sorted({*choices, *generated}, key=place_order)
    else:
        places = choices
    start_idx = next((i for i, p in enumerate(places) if p not in summarized), None)
    if start_idx is None:
        return PromptScope.WHOLE, None
    end_idx = min(start_idx + _DEFAULT_BATCH - 1, len(places) - 1)
    return PromptScope.PARTS, (show_place(places[start_idx]), show_place(places[end_idx]))


def _load_story(entry_id: UUID, *, mode: PrivacyMode) -> StoredWork:
    story = selectors.get_fiction(entry_id, mode=mode)
    names = list(vault.list_names(entry_id, mode=mode))
    primary_name = names[0].text if names else ""
    other_names = [name.text for name in names[1:]]
    credit_mode = mode if story.nsfw else PrivacyMode.PUBLIC
    authors = [
        credit.person.name
        for credit in people.list_credits(entry_id, mode=credit_mode)
        if credit.role == "author"
    ]
    chapters = list(selectors.list_chapters(entry_id, mode=mode))
    choices = selectors.chapter_choices(entry_id, mode=mode)
    summarized = {chapter.place for chapter in chapters if chapter.summary}
    default_scope, default_range = _default_scope_and_range(story, choices, summarized)
    stored_parts = tuple(
        StoredPart(
            pk=chapter.pk,
            rev=chapter.rev,
            key=_place_key(chapter.place),
            label=show_place(chapter.place),
            title=chapter.title,
            summary=chapter.summary,
        )
        for chapter in chapters
    )
    uses_volumes = bool(story.volume_list)
    return StoredWork(
        entry_id=story.pk,
        kind=Fiction.entry_kind(),
        rev=story.rev,
        primary_name=primary_name,
        all_names=tuple(name.text for name in names),
        meta_line=build_meta_line(other_names, "Tác giả", authors),
        summary=story.summary,
        ideas=story.ideas,
        parts=stored_parts,
        default_scope=default_scope,
        default_range=default_range,
        has_parts=True,
        change_url_name="admin:fiction_fiction_change",
        stage_example=_VOLUME_STAGE_EXAMPLE if uses_volumes else STORY_WORDS.stage_example_range,
        nsfw=story.nsfw,
        uses_volumes=uses_volumes,
    )


def _places_between(
    entry_id: UUID, first_text: str, last_text: str, *, mode: PrivacyMode
) -> list[PartLine]:
    story = selectors.get_fiction(entry_id, mode=mode)
    try:
        first = read_place(first_text)
        last = read_place(last_text)
    except ValueError:
        raise InvalidPartRange(STORY_WORDS.range_error) from None
    first_key, last_key = place_order(first), place_order(last)
    if first_key > last_key:
        raise InvalidPartRange(STORY_WORDS.range_error)

    volumes = story.volume_list
    unknown_count = not volumes and not story.chapter_count
    unknown_groups = {index for index, count in enumerate(volumes, start=1) if count == 0}
    choices = selectors.chapter_choices(entry_id, mode=mode)
    sliced = [p for p in choices if first_key <= place_order(p) <= last_key]
    sliced_set = set(sliced)

    def in_virtual_list(place: Place) -> bool:
        if place in sliced_set:
            return True
        return (
            place.kind is PlaceKind.CHAPTER
            and place.number == place.number.to_integral_value()
            and place.number >= 1
            and (unknown_count or place.group in unknown_groups)
        )

    found: list[Place] = [first] if in_virtual_list(first) else []
    cur = first
    while True:
        if len(found) > MAX_PROMPT_PARTS:
            raise TooManyPromptParts(STORY_WORDS.too_many_parts_error)
        nxt = selectors.next_place(sliced, cur, chapter_count=story.chapter_count, volumes=volumes)
        if nxt is None or place_order(nxt) > last_key:
            break
        if nxt.kind is PlaceKind.EXTRA and nxt not in sliced_set:
            break
        found.append(nxt)
        cur = nxt

    if not found or len(found) > MAX_PROMPT_PARTS:
        raise TooManyPromptParts(STORY_WORDS.too_many_parts_error)

    by_place = {chapter.place: chapter for chapter in selectors.list_chapters(entry_id, mode=mode)}
    return [
        PartLine(
            key=_place_key(place),
            label=show_place(place),
            title=by_place[place].title if place in by_place else "",
            summary=by_place[place].summary if place in by_place else "",
        )
        for place in found
    ]


def _check_story_part(work: StoredWork, part: ParsedPart) -> str | None:
    if not work.uses_volumes:
        return None
    place = _parse_key(part.key)
    if place.group == 0 and place.kind is PlaceKind.CHAPTER:
        existing_keys = {stored.key for stored in work.parts}
        if part.key not in existing_keys:
            return _MISSING_VOLUME_TEMPLATE.format(line=part.line)
    return None


def _write_chapter(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    existing_id: UUID | None,
    part: ParsedPart,
) -> object:
    if existing_id is None:
        place = _parse_key(part.key)
        return services.add_chapter(
            entry_id,
            mode=mode,
            volume=None if place.group == 0 else place.group,
            kind=place.kind,
            number=place.number,
            title=part.title or "",
            summary=part.summary,
        )
    changes: dict[str, object] = {"summary": part.summary}
    if part.title is not None:
        changes["title"] = part.title
    return services.update_chapter(existing_id, mode=mode, changes=changes)


WORK_TEXT = WorkText(
    kind=Fiction.entry_kind(),
    words=STORY_WORDS,
    load=_load_story,
    places_between=_places_between,
    check_parsed_part=_check_story_part,
    update_work=services.update_fiction,
    write_part=_write_chapter,
)
