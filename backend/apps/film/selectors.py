"""Reads for films and episodes (docs/modules/film.md → Reads). Films go through
`vault.selectors.entry_rows` and episodes through `visible_children`, which apply the
visibility filter; the episode counts are computed from the visible rows."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db.models import (
    Count,
    IntegerField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    UUIDField,
)
from django.db.models.expressions import BaseExpression
from django.db.models.functions import Coalesce

from apps.film.models import Episode, Film
from apps.people import selectors as people
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode


class EpisodeNotFound(vault.NotFoundError):
    """No episode with this id whose film is visible and live in this mode."""


def _count(expression: Count, **filters: object) -> Coalesce:
    # A subquery per count: a join would multiply rows with any other join on the film.
    per_film = Episode.objects.filter(film=OuterRef("pk"), **filters).order_by().values("film")
    rows = per_film.annotate(n=expression).values("n")
    return Coalesce(Subquery(rows, output_field=IntegerField()), 0)


def _with_counts(films: QuerySet[Film]) -> QuerySet[Film]:
    return films.annotate(
        episode_count=_count(Count("pk")),
        season_count=_count(Count("season", distinct=True)),
        watched_count=_count(Count("pk"), watched=True),
    )


# Annotations on film rows: the source story ("Chuyển thể từ"), only when it is visible.
SOURCE, SOURCE_NAME = "pv_source", "pv_source_name"


def _with_source(films: QuerySet[Film], *, mode: PrivacyMode) -> QuerySet[Film]:
    # A link between two entries: the story shows only when visible and live (both ends).
    story = vault.entry_rows(Entry.objects.filter(pk=OuterRef("adapted_from")), mode=mode)
    annotations: dict[str, BaseExpression] = {
        SOURCE: Subquery(story.values("pk")[:1], output_field=UUIDField()),
        SOURCE_NAME: Subquery(story.values(vault.PRIMARY_NAME)[:1]),
    }
    return films.annotate(**annotations)


def list_film(
    *,
    mode: PrivacyMode,
    status: str | None = None,
    format: str | None = None,
    style: str | None = None,
    country_id: UUID | None = None,
    person_id: UUID | None = None,
    adapted: bool | None = None,
    source_id: UUID | None = None,
    tag_ids: Sequence[UUID] = (),
    only_nsfw: bool = False,
) -> QuerySet[Film]:
    """Visible live films, newest first, narrowed by the filters that are given. A film
    whose source this mode cannot see counts as not adapted: the link vanishes, and so
    does the filter hit."""
    films = Film.objects.order_by("-created_at", "-id")
    if status is not None:
        films = films.filter(status=status)
    if format is not None:
        films = films.filter(format=format)
    if style is not None:
        films = films.filter(style=style)
    if country_id is not None:
        films = films.filter(country_id=country_id)
    if person_id is not None:  # through the credits this mode sees
        films = films.filter(pk__in=people.credited_work_ids(person_id, mode=mode))
    shown = vault.entry_rows(films, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)
    rows = _with_source(_with_counts(shown), mode=mode)
    if adapted is not None:
        rows = rows.filter(**{f"{SOURCE}__isnull": not adapted})
    if source_id is not None:
        rows = rows.filter(**{SOURCE: source_id})
    return rows


def get_film(entry_id: UUID, *, mode: PrivacyMode) -> Film:
    film = list_film(mode=mode).filter(pk=entry_id).first()
    if film is None:
        raise vault.EntryNotFound
    return film


def list_episodes(film_id: UUID, *, mode: PrivacyMode) -> QuerySet[Episode]:
    """The episodes of a visible live film in order; a hidden film answers like a missing
    one, so its list is never shown as empty."""
    if not vault.visible(Film.objects.filter(pk=film_id), mode=mode).exists():
        raise vault.EntryNotFound
    episodes = Episode.objects.filter(film_id=film_id).order_by("season", "number")
    return vault.visible_children(episodes, mode=mode, owner="film")


def get_episode(episode_id: UUID, *, mode: PrivacyMode) -> Episode:
    episode = vault.visible_children(
        Episode.objects.filter(pk=episode_id), mode=mode, owner="film"
    ).first()
    if episode is None:
        raise EpisodeNotFound
    return episode


@dataclass(frozen=True)
class SeasonSummary:
    season: int
    episodes: int
    watched: int
    undated: int


def episodes_by_season(film_id: UUID, *, mode: PrivacyMode) -> list[SeasonSummary]:
    """How many episodes each season of a visible film has, how many are watched, and how
    many of those have no watch date."""
    rows = (
        list_episodes(film_id, mode=mode)
        .order_by("season")
        .values("season")
        .annotate(
            episodes=Count("pk"),
            # Distinct alias from the `watched` column so `Q(watched=True)` below reads the field.
            watched_count=Count("pk", filter=Q(watched=True)),
            undated=Count("pk", filter=Q(watched=True, watched_on__isnull=True)),
        )
    )
    return [
        SeasonSummary(
            season=row["season"],
            episodes=row["episodes"],
            watched=row["watched_count"],
            undated=row["undated"],
        )
        for row in rows
    ]
