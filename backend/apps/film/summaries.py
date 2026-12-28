"""AI summary adapter for films (`film.film`, docs/modules/work-parts.md)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from apps.film import selectors, services
from apps.film.models import Film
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
from shared.work_place import FILM_RANGE, RangeEnd, read_range_end, read_range_ends, show_episode


def _episode_key(season: int, number: int) -> str:
    return f"{season}:{number}"


def _parse_key(key: str) -> tuple[int, int]:
    season_s, number_s = key.split(":", 1)
    return int(season_s), int(number_s)


def _parse_film_place(text: str) -> tuple[str, str]:
    end = read_range_end(text, style=FILM_RANGE, after=RangeEnd(None, Decimal(1)))
    if end.group is None or end.number is None:
        raise ValueError("episode requires season and number")
    season, number = end.group, int(end.number)
    return _episode_key(season, number), show_episode(season, number)


def _looks_like_film_part(text: str) -> bool:
    if not any(ch.isalpha() for ch in text):
        return False
    try:
        end = read_range_end(text, style=FILM_RANGE)
    except ValueError:
        return False
    return end.number is not None


FILM_WORDS = WorkWords(
    work_word="phim",
    part_word="tập",
    parts_label="Từng tập",
    whole_label="Cả phim",
    parts_section="Từng tập",
    stage_example_range="mùa 1, tập 4 - 9",
    range_error="Từ và Đến ghi như Mùa 1 tập 1 và Mùa 1 tập 12; chỗ đầu không sau chỗ cuối.",
    too_many_parts_error="Chọn từ 1 đến 200 tập một lần.",
    bad_part_line_example="“### Mùa 1 tập 3: Tên”",
    bad_stage_line_example="“### Đại hội tông môn (mùa 1, tập 4 - 9)”",
    range_help="Tối đa 200 tập một lần. Ví dụ: Mùa 1 tập 1 và Mùa 1 tập 12.",
    range_style=FILM_RANGE,
    parse_part_place=_parse_film_place,
    looks_like_part=_looks_like_film_part,
)


def _load_film(entry_id: UUID, *, mode: PrivacyMode) -> StoredWork:
    film = selectors.get_film(entry_id, mode=mode)
    names = list(vault.list_names(entry_id, mode=mode))
    primary_name = names[0].text if names else ""
    other_names = [name.text for name in names[1:]]
    credit_mode = mode if film.nsfw else PrivacyMode.PUBLIC
    directors = [
        credit.person.name
        for credit in people.list_credits(entry_id, mode=credit_mode)
        if credit.role == "director"
    ]
    episodes = list(selectors.list_episodes(entry_id, mode=mode))
    first_missing = next((ep for ep in episodes if not ep.summary), None)
    if not episodes or first_missing is None:
        default_scope = PromptScope.WHOLE
        default_range: tuple[str, str] | None = None
    else:
        default_scope = PromptScope.PARTS
        in_season = [
            ep
            for ep in episodes
            if ep.season == first_missing.season and ep.number >= first_missing.number
        ][:MAX_PROMPT_PARTS]
        default_range = (
            show_episode(in_season[0].season, in_season[0].number),
            show_episode(in_season[-1].season, in_season[-1].number),
        )
    stored_parts = tuple(
        StoredPart(
            pk=episode.pk,
            rev=episode.rev,
            key=_episode_key(episode.season, episode.number),
            label=show_episode(episode.season, episode.number),
            title=episode.title,
            summary=episode.summary,
        )
        for episode in episodes
    )
    return StoredWork(
        entry_id=film.pk,
        kind=Film.entry_kind(),
        rev=film.rev,
        primary_name=primary_name,
        all_names=tuple(name.text for name in names),
        meta_line=build_meta_line(other_names, "Đạo diễn", directors),
        summary=film.summary,
        ideas=film.ideas,
        parts=stored_parts,
        default_scope=default_scope,
        default_range=default_range,
        has_parts=bool(episodes),
        change_url_name="admin:film_film_change",
        stage_example=FILM_WORDS.stage_example_range,
        nsfw=film.nsfw,
        uses_volumes=False,
    )


def _places_between(
    entry_id: UUID, first_text: str, last_text: str, *, mode: PrivacyMode
) -> list[PartLine]:
    episodes = list(selectors.list_episodes(entry_id, mode=mode))
    try:
        parsed = read_range_ends(first_text, last_text, style=FILM_RANGE)
    except ValueError:
        raise InvalidPartRange(FILM_WORDS.range_error) from None
    if (
        parsed is None
        or parsed.first.group is None
        or parsed.first.number is None
        or parsed.last.group is None
        or parsed.last.number is None
    ):
        raise InvalidPartRange(FILM_WORDS.range_error)

    start_pair = (parsed.first.group, int(parsed.first.number))
    end_pair = (parsed.last.group, int(parsed.last.number))
    selected = [ep for ep in episodes if start_pair <= (ep.season, ep.number) <= end_pair]
    if not selected or len(selected) > MAX_PROMPT_PARTS:
        raise TooManyPromptParts(FILM_WORDS.too_many_parts_error)
    return [
        PartLine(
            key=_episode_key(ep.season, ep.number),
            label=show_episode(ep.season, ep.number),
            title=ep.title,
            summary=ep.summary,
        )
        for ep in selected
    ]


def _check_film_part(work: StoredWork, part: ParsedPart) -> str | None:
    return None


def _write_episode(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    existing_id: UUID | None,
    part: ParsedPart,
) -> object:
    changes: dict[str, object] = {"summary": part.summary}
    if part.title is not None:
        changes["title"] = part.title
    if existing_id is None:
        season, number = _parse_key(part.key)
        return services.add_episode(
            entry_id, mode=mode, season=season, number=number, changes=changes
        )
    return services.update_episode(existing_id, mode=mode, changes=changes)


WORK_TEXT = WorkText(
    kind=Film.entry_kind(),
    words=FILM_WORDS,
    load=_load_film,
    places_between=_places_between,
    check_parsed_part=_check_film_part,
    update_work=services.update_film,
    write_part=_write_episode,
)
