"""Films and episodes API (docs/modules/film.md → Reads, API, admin). Names, tags,
rating, sensitivity and the trash use the vault endpoints."""

# No `from __future__ import annotations`: ninja builds query-parameter models from the
# real types.
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.film import selectors, services
from apps.film.models import Episode, Film, FilmFormat, FilmStyle
from apps.film.schemas import (
    EpisodeOut,
    EpisodePatch,
    EpisodeRangeIn,
    FilmIn,
    FilmOut,
    FilmPatch,
    WatchedUpToIn,
)
from apps.vault import services as vault
from apps.vault.models import ProgressStatus
from apps.vault.schemas import MAX_TAG_FILTER, ErrorOut
from shared.privacy import request_mode

router = Router(tags=["film"])
episodes_router = Router(tags=["film"])


@router.get("", response=list[FilmOut], summary="Films visible in this mode")
@paginate(LimitOffsetPagination)
def list_film(
    request: HttpRequest,
    status: ProgressStatus | None = None,
    format: FilmFormat | None = None,
    style: FilmStyle | None = None,
    country: UUID | None = None,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> QuerySet[Film]:
    return selectors.list_film(
        mode=request_mode(request),
        status=status,
        format=format,
        style=style,
        country_id=country,
        tag_ids=tags,
    )


@router.post("", response={201: FilmOut, 400: ErrorOut}, summary="Add a film")
def create_film(request: HttpRequest, payload: FilmIn) -> Status[Film]:
    film = services.create_film(
        mode=request_mode(request),
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        format=payload.format,
        style=payload.style,
        cast_text=payload.cast_text,
        nsfw=payload.nsfw,
        work=vault.WorkData(
            country_id=payload.country,
            original_language_id=payload.original_language,
            year=payload.year,
            release_status=payload.release_status,
            status=payload.status,
            progress=payload.progress,
            creators_text=payload.creators_text,
            review=payload.review,
        ),
    )
    return Status(201, film)


@router.get("/{entry_id}", response={200: FilmOut, 404: ErrorOut}, summary="One film")
def get_film(request: HttpRequest, entry_id: UUID) -> Film:
    return selectors.get_film(entry_id, mode=request_mode(request))


@router.patch(
    "/{entry_id}", response={200: FilmOut, 400: ErrorOut, 404: ErrorOut}, summary="Change"
)
def update_film(request: HttpRequest, entry_id: UUID, payload: FilmPatch) -> Film:
    return services.update_film(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.dict(exclude_unset=True),
    )


@router.get(
    "/{entry_id}/episodes",
    response={200: list[EpisodeOut], 404: ErrorOut},
    summary="The film's episodes in order",
)
@paginate(LimitOffsetPagination)
def list_episodes(request: HttpRequest, entry_id: UUID) -> QuerySet[Episode]:
    return selectors.list_episodes(entry_id, mode=request_mode(request))


@router.post(
    "/{entry_id}/episodes",
    response={201: list[EpisodeOut], 400: ErrorOut, 404: ErrorOut},
    summary="Add the missing episodes of a range",
)
def add_episodes(
    request: HttpRequest, entry_id: UUID, payload: EpisodeRangeIn
) -> Status[list[Episode]]:
    added = services.add_episodes(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        season=payload.season,
        first=payload.first,
        last=payload.last,
    )
    return Status(201, added)


@router.post(
    "/{entry_id}/episodes/watched-up-to",
    response={200: FilmOut, 400: ErrorOut, 404: ErrorOut},
    summary="Mark every episode up to this one watched",
)
def mark_watched_up_to(request: HttpRequest, entry_id: UUID, payload: WatchedUpToIn) -> Film:
    return services.mark_watched_up_to(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        season=payload.season,
        number=payload.number,
    )


@episodes_router.patch(
    "/{episode_id}",
    response={200: EpisodeOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change an episode",
)
def update_episode(request: HttpRequest, episode_id: UUID, payload: EpisodePatch) -> Episode:
    return services.update_episode(
        episode_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.dict(exclude_unset=True),
    )


@episodes_router.delete(
    "/{episode_id}", response={204: None, 404: ErrorOut}, summary="Remove an episode"
)
def remove_episode(request: HttpRequest, episode_id: UUID) -> Status[None]:
    services.remove_episode(episode_id, mode=request_mode(request), now=vault.clock.now())
    return Status(204, None)
