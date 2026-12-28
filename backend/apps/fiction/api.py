"""Stories and chapters API (docs/modules/fiction.md, docs/modules/work-parts.md).

Names, tags, rating, the NSFW mark and the trash use the vault endpoints."""

# No `from __future__ import annotations`: ninja builds query-parameter models from the
# real types.
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.fiction import selectors, services
from apps.fiction.models import Chapter, Fiction, FictionFormat
from apps.fiction.schemas import (
    ChapterIn,
    ChapterOut,
    ChapterPatch,
    FictionIn,
    FictionOut,
    FictionPatch,
    ProgressIn,
)
from apps.vault import services as vault
from apps.vault.models import ProgressStatus
from apps.vault.schemas import MAX_TAG_FILTER, ErrorOut
from shared.privacy import nsfw_only, request_mode
from shared.work_place import Place

router = Router(tags=["fiction"])
chapters_router = Router(tags=["fiction"])


def _place_in(value: ProgressIn | None) -> Place | None:
    if value is None:
        return None
    return services.make_place(volume=value.volume, kind=value.kind, number=value.number)


@router.get("", response=list[FictionOut], summary="Stories visible in this mode")
@paginate(LimitOffsetPagination)
def list_fiction(
    request: HttpRequest,
    status: ProgressStatus | None = None,
    format: FictionFormat | None = None,
    country: UUID | None = None,
    person: UUID | None = None,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> QuerySet[Fiction]:
    return selectors.list_fiction(
        mode=request_mode(request),
        only_nsfw=nsfw_only(request),
        status=status,
        format=format,
        country_id=country,
        person_id=person,
        tag_ids=tags,
    )


@router.post("", response={201: FictionOut, 400: ErrorOut}, summary="Add a story")
def create_fiction(request: HttpRequest, payload: FictionIn) -> Status[Fiction]:
    story = services.create_fiction(
        mode=request_mode(request),
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        format=payload.format,
        chapter_count=payload.chapter_count,
        volume_chapters=payload.volume_chapters,
        progress=_place_in(payload.progress),
        nsfw=nsfw_only(request),
        work=vault.work_data(payload.dict()),
    )
    return Status(201, story)


@router.get("/{entry_id}", response={200: FictionOut, 404: ErrorOut}, summary="One story")
def get_fiction(request: HttpRequest, entry_id: UUID) -> Fiction:
    return selectors.get_fiction(entry_id, mode=request_mode(request))


@router.patch(
    "/{entry_id}", response={200: FictionOut, 400: ErrorOut, 404: ErrorOut}, summary="Change"
)
def update_fiction(request: HttpRequest, entry_id: UUID, payload: FictionPatch) -> Fiction:
    changes = payload.dict(exclude_unset=True)
    if "progress" in payload.model_fields_set:
        changes["progress"] = _place_in(payload.progress)
    return services.update_fiction(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=changes,
    )


@router.post(
    "/{entry_id}/next-chapter",
    response={200: FictionOut, 400: ErrorOut, 404: ErrorOut},
    summary="Move progress to the next chapter",
)
def next_chapter(request: HttpRequest, entry_id: UUID) -> Fiction:
    return services.next_chapter(entry_id, mode=request_mode(request), now=vault.clock.now())


@router.get(
    "/{entry_id}/chapters",
    response={200: list[ChapterOut], 404: ErrorOut},
    summary="The story's chapters in order",
)
@paginate(LimitOffsetPagination)
def list_chapters(request: HttpRequest, entry_id: UUID) -> QuerySet[Chapter]:
    return selectors.list_chapters(entry_id, mode=request_mode(request))


@router.post(
    "/{entry_id}/chapters",
    response={201: ChapterOut, 400: ErrorOut, 404: ErrorOut},
    summary="Add a chapter",
)
def add_chapter(request: HttpRequest, entry_id: UUID, payload: ChapterIn) -> Status[Chapter]:
    marked = payload.marked if "marked" in payload.model_fields_set else None
    chapter = services.add_chapter(
        entry_id,
        mode=request_mode(request),
        volume=payload.volume,
        kind=payload.kind,
        number=payload.number,
        title=payload.title,
        marked=marked,
        note=payload.note,
        summary=payload.summary,
    )
    return Status(201, chapter)


@chapters_router.patch(
    "/{chapter_id}",
    response={200: ChapterOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change a chapter",
)
def update_chapter(request: HttpRequest, chapter_id: UUID, payload: ChapterPatch) -> Chapter:
    return services.update_chapter(
        chapter_id,
        mode=request_mode(request),
        changes=payload.dict(exclude_unset=True),
    )


@chapters_router.delete(
    "/{chapter_id}", response={204: None, 404: ErrorOut}, summary="Remove a chapter"
)
def remove_chapter(request: HttpRequest, chapter_id: UUID) -> Status[None]:
    services.remove_chapter(chapter_id, mode=request_mode(request))
    return Status(204, None)
