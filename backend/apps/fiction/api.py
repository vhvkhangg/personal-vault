"""Stories API (docs/modules/fiction.md → API). Names, tags, rating, the NSFW mark and
the trash use the vault endpoints."""

# No `from __future__ import annotations`: ninja builds query-parameter models from the
# real types.
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.fiction import selectors, services
from apps.fiction.models import Fiction, FictionFormat
from apps.fiction.schemas import FictionIn, FictionOut, FictionPatch
from apps.vault import services as vault
from apps.vault.models import ProgressStatus
from apps.vault.schemas import MAX_TAG_FILTER, ErrorOut
from shared.privacy import nsfw_only, request_mode

router = Router(tags=["fiction"])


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
        progress=payload.progress,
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
    return services.update_fiction(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.dict(exclude_unset=True),
    )
