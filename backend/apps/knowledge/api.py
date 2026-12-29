"""Notes API. Name, tag, favourite and trash writes use the vault API."""

from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.knowledge import selectors, services
from apps.knowledge.models import Note
from apps.knowledge.page import NotePage, note_page
from apps.knowledge.schemas import NoteIn, NoteOut, NotePageOut, NotePatch
from apps.vault import services as vault
from apps.vault.schemas import MAX_TAG_FILTER, ErrorOut
from shared.privacy import nsfw_only, request_mode

router = Router(tags=["notes"])


@router.get("", response=list[NoteOut], summary="Notes visible in this mode")
@paginate(LimitOffsetPagination)
def list_notes(
    request: HttpRequest,
    favorite: bool | None = None,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> QuerySet[Note]:
    return selectors.list_notes(mode=request_mode(request), tag_ids=tags, favorite=favorite)


@router.post("", response={201: NoteOut, 400: ErrorOut}, summary="Add a note")
def create_note(request: HttpRequest, payload: NoteIn) -> Status[Note]:
    mode = request_mode(request)
    vault.check_nsfw(Note.entry_kind(), mode=mode, nsfw=nsfw_only(request))
    note = services.create_note(
        mode=mode,
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        body=payload.body,
    )
    return Status(201, note)


@router.get("/{entry_id}", response={200: NoteOut, 404: ErrorOut}, summary="One note")
def get_note(request: HttpRequest, entry_id: UUID) -> Note:
    return selectors.get_note(entry_id, mode=request_mode(request))


@router.get(
    "/{entry_id}/page",
    response={200: NotePageOut, 404: ErrorOut},
    summary="One note laid out, with its links and backlinks",
)
def get_note_page(request: HttpRequest, entry_id: UUID) -> NotePage:
    return note_page(entry_id, mode=request_mode(request))


@router.patch(
    "/{entry_id}", response={200: NoteOut, 400: ErrorOut, 404: ErrorOut}, summary="Edit the body"
)
def update_note(request: HttpRequest, entry_id: UUID, payload: NotePatch) -> Note:
    return services.update_note(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.model_dump(exclude_unset=True),
    )
