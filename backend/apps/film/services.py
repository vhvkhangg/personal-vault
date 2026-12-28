"""Writes for films and their episodes (docs/modules/film.md, docs/modules/work-parts.md).

A film's create and update check the film's own fields, then let `vault.create_work` /
`update_work` check the shared ones and write (Template Method, vault.md → Phase 3).
Episodes are synced records of their own (`insert_record`, `save_record`, `delete_record`):
editing one never stamps its film, and every write rebuilds the film's search document and
assistant chunks via `vault.index_piece`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.fiction import selectors as fiction
from apps.film import selectors
from apps.film.models import (
    DUPLICATE_EPISODE_MESSAGE,
    EPISODE_NOTE_NEEDS_MARK_MESSAGE,
    EPISODE_NUMBER_MAX,
    EPISODE_NUMBERS_FROM_ONE_MESSAGE,
    EPISODE_RANGE_MESSAGE,
    Episode,
    Film,
    FilmFormat,
    FilmStyle,
)
from apps.vault import services as vault
from apps.vault.models import Entry
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode

FILM_FIELDS = frozenset({"format", "style", "adapted_from"})
EPISODE_FIELDS = frozenset({"season", "number", *vault.PART_FIELDS})
EPISODES_PER_ADD = 500


class InvalidFilmValue(VaultError, ValueError):
    """A film's format and style must be in their lists; its source is a story id."""

    public_message = (
        "Định dạng hoặc hình thức phim không có trong danh sách, hoặc truyện gốc không đúng."
    )


class InvalidEpisodeRange(VaultError, ValueError):
    """Seasons and numbers start at 1, the first is at most the last, 500 at once."""

    public_message = EPISODE_RANGE_MESSAGE


class InvalidEpisodeValue(VaultError, ValueError):
    """An episode field is out of range or has an invalid key or value."""

    public_message = "Thông tin tập không hợp lệ."


class InvalidEpisodeNumber(InvalidEpisodeValue):
    public_message = EPISODE_NUMBERS_FROM_ONE_MESSAGE


class DuplicateEpisode(VaultError):
    public_message = DUPLICATE_EPISODE_MESSAGE


class EpisodeNoteNeedsMark(vault.MarkOffWithNote):
    public_message = EPISODE_NOTE_NEEDS_MARK_MESSAGE


def _cleaned_own(values: Mapping[str, object], *, mode: PrivacyMode) -> dict[str, object]:
    """The film's own fields in `values`, checked and normalised."""
    cleaned = dict(values)
    if "format" in values and values["format"] not in FilmFormat.values:
        raise InvalidFilmValue
    if "style" in values and values["style"] not in FilmStyle.values:
        raise InvalidFilmValue
    if "adapted_from" in values:
        cleaned["adapted_from"] = _source(values["adapted_from"], mode=mode)
    return cleaned


def _source(value: object, *, mode: PrivacyMode) -> Entry | None:
    """The source story, one this mode sees (a hidden one is "not found")."""
    if value is None:
        return None
    if not isinstance(value, UUID):
        raise InvalidFilmValue
    return fiction.get_fiction(value, mode=mode)


def create_film(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    format: FilmFormat,
    style: FilmStyle,
    adapted_from: UUID | None = None,
    work: vault.WorkData = vault.WorkData(),  # noqa: B008 - frozen, never mutated
    nsfw: bool = False,
) -> Film:
    # Before the source is looked up: the refusal is the same whatever the source is.
    vault.check_nsfw(Film.entry_kind(), mode=mode, nsfw=nsfw)
    own = _cleaned_own(
        {"format": format, "style": style, "adapted_from": adapted_from},
        mode=mode,
    )
    film = vault.create_work(
        Film,
        mode=mode,
        now=now,
        names=names,
        work=work,
        nsfw=nsfw,
        **own,
    )
    return selectors.get_film(film.pk, mode=mode)


def update_film(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Film:
    if "adapted_from" in changes and not source_changes(
        entry_id, changes["adapted_from"], mode=mode
    ):
        changes = {k: v for k, v in changes.items() if k != "adapted_from"}
    own = _cleaned_own({k: v for k, v in changes.items() if k in FILM_FIELDS}, mode=mode)
    film = vault.update_work(
        Film, entry_id, mode=mode, now=now, changes={**changes, **own}, own_fields=FILM_FIELDS
    )
    return selectors.get_film(film.pk, mode=mode)


def source_changes(entry_id: UUID, source_id: object, *, mode: PrivacyMode) -> bool:
    """Is this another source than the one this mode sees (a hidden one reads as none)?
    Resending what is shown writes nothing and keeps a hidden link; without the PIN an NSFW
    source stays (`vault.LinkedToNsfw`). The admin form asks this too."""
    film = selectors.get_film(entry_id, mode=mode)
    if source_id == getattr(film, selectors.SOURCE, None):
        return False
    vault.check_link_change(film.adapted_from, mode=mode)
    return True


# --- episodes -------------------------------------------------------------------------


def _clean_number(value: object) -> int:
    if type(value) is not int or not 1 <= value <= EPISODE_NUMBER_MAX:
        raise InvalidEpisodeNumber
    return value


def check_episode_range(season: object, first: object, last: object) -> tuple[int, int, int]:
    """Validate `(season, first, last)` for adding a range of episodes (services and admin)."""
    if type(season) is not int or type(first) is not int or type(last) is not int:
        raise InvalidEpisodeRange
    if not all(1 <= value <= EPISODE_NUMBER_MAX for value in (season, first, last)):
        raise InvalidEpisodeRange
    if not first <= last or last - first + 1 > EPISODES_PER_ADD:
        raise InvalidEpisodeRange
    return season, first, last


def check_episode_unique(
    film_id: UUID,
    *,
    mode: PrivacyMode,
    season: int,
    number: int,
    exclude: UUID | None = None,
) -> None:
    """Refuse a duplicate `(film, season, number)` before saving (used by admin forms)."""
    existing = selectors.list_episodes(film_id, mode=mode).filter(season=season, number=number)
    if exclude is not None:
        existing = existing.exclude(pk=exclude)
    if existing.exists():
        raise DuplicateEpisode


@contextmanager
def _unique_episode() -> Iterator[None]:
    try:
        with transaction.atomic():
            yield
    except IntegrityError:
        raise DuplicateEpisode from None


@transaction.atomic
def add_episode(
    film_id: UUID,
    *,
    mode: PrivacyMode,
    season: int,
    number: int,
    changes: Mapping[str, object],
) -> Episode:
    """Insert one episode with title/summary/mark/note without stamping its film."""
    film = selectors.get_film(film_id, mode=mode)
    cleaned_season = _clean_number(season)
    cleaned_number = _clean_number(number)
    if set(changes) - vault.PART_FIELDS:
        raise InvalidEpisodeValue
    part = vault.clean_part(changes, current=None, mark_off_error=EpisodeNoteNeedsMark)
    episode = Episode(
        film=film,
        season=cleaned_season,
        number=cleaned_number,
        title=str(part.get("title", "")),
        marked=bool(part.get("marked", False)),
        note=str(part.get("note", "")),
        summary=str(part.get("summary", "")),
    )
    with _unique_episode():
        vault.insert_record(episode)
    vault.index_piece(episode)
    return episode


@transaction.atomic
def add_episodes(
    film_id: UUID, *, mode: PrivacyMode, season: int, first: int, last: int
) -> list[Episode]:
    """Add the numbers `first..last` of `season` that the film does not have yet; each
    new episode gets its own `rev` and outbox row, and the index is rebuilt once."""
    film = selectors.get_film(film_id, mode=mode)
    season, first, last = check_episode_range(season, first, last)
    existing = set(
        Episode.objects.filter(film=film, season=season, number__range=(first, last)).values_list(
            "number", flat=True
        )
    )
    added = [
        Episode(film=film, season=season, number=number)
        for number in range(first, last + 1)
        if number not in existing
    ]
    for episode in added:
        vault.insert_record(episode)
    if added:  # nothing new: no write, no reindex
        vault.index_piece(added[0])
    return added


@transaction.atomic
def update_episode(
    episode_id: UUID, *, mode: PrivacyMode, changes: Mapping[str, object]
) -> Episode:
    """Edit any field of an episode without stamping its film."""
    episode = selectors.get_episode(episode_id, mode=mode)
    if set(changes) - EPISODE_FIELDS:
        raise InvalidEpisodeValue
    values: dict[str, Any] = {}
    if "season" in changes:
        values["season"] = _clean_number(changes["season"])
    if "number" in changes:
        values["number"] = _clean_number(changes["number"])
    part_changes = {k: v for k, v in changes.items() if k in vault.PART_FIELDS}
    if part_changes:
        values.update(
            vault.clean_part(part_changes, current=episode, mark_off_error=EpisodeNoteNeedsMark)
        )
    changed = [key for key, value in values.items() if getattr(episode, key) != value]
    if not changed:  # nothing to change: no write, no sync churn
        return episode
    for key in changed:
        setattr(episode, key, values[key])
    with _unique_episode():
        vault.save_record(episode, fields=changed)
    vault.index_piece(episode)
    return episode


@transaction.atomic
def remove_episode(episode_id: UUID, *, mode: PrivacyMode) -> None:
    """Delete an episode for good without stamping its film."""
    episode = selectors.get_episode(episode_id, mode=mode)
    vault.delete_record(episode)
    vault.index_piece(episode)
