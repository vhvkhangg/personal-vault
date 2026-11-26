"""Writes for films and their episodes (docs/modules/film.md → Use cases).

A film's create and update check the film's own fields, then let `vault.create_work` /
`update_work` check the shared ones and write (Template Method, vault.md → Phase 3).
Every episode write stamps its film (`save_with_stamp`), so sync sees the change.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.film import selectors
from apps.film.models import (
    CAST_MAX_LENGTH,
    EPISODE_NUMBER_MAX,
    EPISODE_TITLE_MAX_LENGTH,
    Episode,
    Film,
    FilmFormat,
    FilmStyle,
)
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode, Sensitivity

FILM_FIELDS = frozenset({"format", "style", "cast_text"})
EPISODE_FIELDS = frozenset({"title", "watched", "watched_on"})
EPISODES_PER_ADD = 500


class InvalidFilmValue(VaultError, ValueError):
    """A film's format and style must be in their lists; the cast up to 500 characters."""

    public_message = "Unknown film format or style, or a cast over 500 characters."


class InvalidEpisodeRange(VaultError, ValueError):
    """Seasons and numbers start at 1, the first is at most the last, 500 at once."""

    public_message = (
        "Seasons and episode numbers start at 1; the first is at most the last;"
        " at most 500 episodes at once."
    )


class InvalidEpisodeValue(VaultError, ValueError):
    """An episode change: a title up to 200 characters, a watched mark, a date only when
    watched."""

    public_message = "An episode has a title up to 200 characters and a date only when watched."


def _cleaned_own(values: Mapping[str, object]) -> dict[str, object]:
    """The film's own fields in `values`, checked and normalised."""
    cleaned = dict(values)
    if "format" in values and values["format"] not in FilmFormat.values:
        raise InvalidFilmValue
    if "style" in values and values["style"] not in FilmStyle.values:
        raise InvalidFilmValue
    if "cast_text" in values:
        cast = values["cast_text"]
        if not isinstance(cast, str):
            raise InvalidFilmValue
        cleaned["cast_text"] = unicodedata.normalize("NFC", cast).strip()
        if len(cleaned["cast_text"]) > CAST_MAX_LENGTH:  # type: ignore[arg-type]
            raise InvalidFilmValue
    return cleaned


def create_film(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    format: FilmFormat,
    style: FilmStyle,
    cast_text: str = "",
    work: vault.WorkData = vault.WorkData(),  # noqa: B008 - frozen, never mutated
    nsfw: bool = False,
    sensitivity_override: Sensitivity | None = None,
) -> Film:
    own = _cleaned_own({"format": format, "style": style, "cast_text": cast_text})
    film = vault.create_work(
        Film,
        mode=mode,
        now=now,
        names=names,
        work=work,
        nsfw=nsfw,
        sensitivity_override=sensitivity_override,
        **own,
    )
    return selectors.get_film(film.pk, mode=mode)


def update_film(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Film:
    own = _cleaned_own({k: v for k, v in changes.items() if k in FILM_FIELDS})
    film = vault.update_work(
        Film, entry_id, mode=mode, now=now, changes={**changes, **own}, own_fields=FILM_FIELDS
    )
    return selectors.get_film(film.pk, mode=mode)


# --- episodes -------------------------------------------------------------------------


def _is_number(value: object) -> bool:
    return type(value) is int and 1 <= value <= EPISODE_NUMBER_MAX


def _stamp(film: Film, *, mode: PrivacyMode, now: datetime) -> None:
    # No film rule reads episodes today, so the check is cheap insurance: every PUBLIC-mode
    # write ends with it (vault.md → Phase 3), and a later rule cannot silently break that.
    vault.save_with_stamp(film, now=now, fields=[])
    vault.ensure_still_visible(film.pk, mode=mode)


@transaction.atomic
def add_episodes(
    film_id: UUID, *, mode: PrivacyMode, now: datetime, season: int, first: int, last: int
) -> list[Episode]:
    """Add the numbers `first..last` of `season` that the film does not have yet; returns
    the added episodes in order."""
    film = selectors.get_film(film_id, mode=mode)
    if not all(map(_is_number, (season, first, last))) or not first <= last:
        raise InvalidEpisodeRange
    if last - first + 1 > EPISODES_PER_ADD:
        raise InvalidEpisodeRange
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
    if added:  # nothing new: no write, no sync churn
        Episode.objects.bulk_create(added)
        _stamp(film, mode=mode, now=now)
    return added


def _episode_values(
    episode: Episode, changes: Mapping[str, object], *, now: datetime
) -> dict[str, Any]:
    """The checked new values of an episode; marking watched dates it today (Vietnam
    time) unless a date is given, unmarking clears the date."""
    if set(changes) - EPISODE_FIELDS:
        raise InvalidEpisodeValue
    values: dict[str, Any] = {}
    if "title" in changes:
        title = changes["title"]
        if not isinstance(title, str):
            raise InvalidEpisodeValue
        values["title"] = unicodedata.normalize("NFC", title).strip()
        if len(values["title"]) > EPISODE_TITLE_MAX_LENGTH:
            raise InvalidEpisodeValue
    watched = changes.get("watched", episode.watched)
    watched_on = changes.get("watched_on", episode.watched_on)
    if type(watched) is not bool:
        raise InvalidEpisodeValue
    # A datetime is a date too; only a plain date is a day.
    if watched_on is not None and type(watched_on) is not date:
        raise InvalidEpisodeValue
    if not watched:
        if changes.get("watched_on") is not None:
            raise InvalidEpisodeValue
        watched_on = None
    elif watched_on is None:
        watched_on = timezone.localdate(now)
    values["watched"], values["watched_on"] = watched, watched_on
    return values


@transaction.atomic
def update_episode(
    episode_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Episode:
    episode = selectors.get_episode(episode_id, mode=mode)
    values = _episode_values(episode, changes, now=now)
    changed = [key for key, value in values.items() if getattr(episode, key) != value]
    if not changed:  # nothing to change: no write, no sync churn
        return episode
    for key in changed:
        setattr(episode, key, values[key])
    episode.save(update_fields=changed)
    _stamp(episode.film, mode=mode, now=now)
    return episode


@transaction.atomic
def mark_watched_up_to(
    film_id: UUID, *, mode: PrivacyMode, now: datetime, season: int, number: int
) -> Film:
    """Every episode up to `season`/`number` (earlier seasons included) becomes watched,
    dated today; episodes already watched keep their date."""
    film = selectors.get_film(film_id, mode=mode)
    if not (_is_number(season) and _is_number(number)):
        raise InvalidEpisodeRange
    before = Q(season__lt=season) | Q(season=season, number__lte=number)
    marked = Episode.objects.filter(before, film=film, watched=False).update(
        watched=True, watched_on=timezone.localdate(now)
    )
    if marked:
        _stamp(film, mode=mode, now=now)
    return selectors.get_film(film.pk, mode=mode)


@transaction.atomic
def remove_episode(episode_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    episode = selectors.get_episode(episode_id, mode=mode)
    film = episode.film
    episode.delete()
    _stamp(film, mode=mode, now=now)
