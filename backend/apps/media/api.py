from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from ninja import File, Form, Router, Status, UploadedFile
from ninja.pagination import LimitOffsetPagination, paginate

from apps.media import selectors, services
from apps.media.models import ContentType, Media
from apps.media.schemas import (
    MediaErrorOut,
    MediaOut,
    MediaPatch,
    MediaTrashOut,
    PictureCheckOut,
    PictureCountsOut,
    PictureLineOut,
)
from apps.vault.schemas import ErrorOut
from shared.privacy import PrivacyMode, nsfw_only, request_mode

router = Router(tags=["media"])
EXTENSIONS = {
    ContentType.JPEG: "jpg",
    ContentType.PNG: "png",
    ContentType.WEBP: "webp",
    ContentType.GIF: "gif",
}
BINARY_PICTURE = {"schema": {"type": "string", "format": "binary"}}


@router.get("", response={200: list[MediaOut], 404: ErrorOut}, summary="Images of a visible entry")
def list_media(request: HttpRequest, entry: UUID) -> list[Media]:
    return selectors.list_media(entry, mode=request_mode(request))


@router.post(
    "", response={201: list[MediaOut], 400: MediaErrorOut, 404: ErrorOut}, url_name="media_add"
)
def add_media(
    request: HttpRequest,
    entry: Form[UUID],
    files: File[list[UploadedFile] | None] = None,
    caption: Form[str] = "",
) -> Status[list[Media]]:
    return Status(
        201,
        services.add_media(entry, mode=request_mode(request), files=files or [], caption=caption),
    )


@router.get(
    "/trash",
    response=list[MediaTrashOut],
    summary="Trashed pictures of visible entries",
)
@paginate(LimitOffsetPagination)
def list_media_trash(request: HttpRequest) -> QuerySet[Media]:
    return selectors.trashed_media_rows(mode=request_mode(request), only_nsfw=nsfw_only(request))


@router.post(
    "/trash/{media_id}/restore",
    response={200: MediaOut, 404: ErrorOut},
    summary="Restore a trashed picture",
)
def restore_media(request: HttpRequest, media_id: UUID) -> Media:
    return services.restore_media(media_id, mode=request_mode(request))


@router.delete(
    "/trash/{media_id}",
    response={204: None, 404: ErrorOut},
    summary="Delete a trashed picture for good",
)
def purge_media(request: HttpRequest, media_id: UUID) -> Status[None]:
    services.purge_media(media_id, mode=request_mode(request))
    return Status(204, None)


# Before `/{media_id}`, which would take "check" for an id.
@router.get(
    "/check",
    response=PictureCheckOut,
    url_name="media_check",
    summary="Files missing or damaged, by name and size, and the state of the long work",
)
def picture_check(request: HttpRequest) -> PictureCheckOut:
    mode = request_mode(request)
    # The progress first, as on the page: "done" never comes with the lines from before the end.
    progress = services.check_progress(mode=mode, only_nsfw=nsfw_only(request))
    if progress.is_working:  # asked every two seconds: no look at the files then
        return PictureCheckOut(
            state=progress.state,
            checked=progress.checked,
            total=progress.total,
            message=progress.message,
            problem="",
            counts=None,
            lines=[],
            more=0,
        )
    look = services.quick_look(mode=mode, only_nsfw=nsfw_only(request))
    shown = look.lines[: services.MAX_LINES]
    return PictureCheckOut(
        state=progress.state,
        checked=progress.checked,
        total=progress.total,
        message=progress.message,
        problem=look.problem,
        counts=PictureCountsOut(
            pictures=look.pictures,
            **{state.value: look.count(state) for state in services.CheckState},
        ),
        lines=[
            PictureLineOut(
                id=line.row.pk,
                entry_id=line.row.entry_id,
                home=line.home,
                file="small" if line.small else "original",
                state=line.state,
            )
            for line in shown
        ],
        more=len(look.lines) - len(shown),
    )


@router.post(
    "/check",
    response={202: None, 400: ErrorOut, 409: ErrorOut},
    summary="Open every picture file kept on this machine, in the background",
)
def start_picture_check(request: HttpRequest) -> Status[None]:
    services.start_check()
    return Status(202, None)


@router.post(
    "/repair",
    response={202: None, 400: ErrorOut, 409: ErrorOut},
    summary="Put missing and damaged files back from their good copy, in the background",
)
def start_picture_repair(request: HttpRequest) -> Status[None]:
    services.start_repair(mode=request_mode(request), only_nsfw=nsfw_only(request))
    return Status(202, None)


@router.patch("/{media_id}", response={200: MediaOut, 400: ErrorOut, 404: ErrorOut})
def update_media(request: HttpRequest, media_id: UUID, payload: MediaPatch) -> Media:
    return services.update_media(
        media_id,
        mode=request_mode(request),
        changes=payload.model_dump(exclude_unset=True),
    )


@router.delete("/{media_id}", response={204: None, 404: ErrorOut})
def trash_media(request: HttpRequest, media_id: UUID) -> Status[None]:
    services.trash_media(media_id, mode=request_mode(request))
    return Status(204, None)


def _picture_response(request: HttpRequest, media_id: UUID, *, small: bool) -> HttpResponse:
    mode = request_mode(request)
    if (
        mode is PrivacyMode.PRIVATE
        and (request.headers.get("Sec-Fetch-Dest") or "").strip().lower() == "document"
    ):
        row = (
            selectors.get_small_media(media_id, mode=mode)
            if small
            else selectors.get_media(media_id, mode=mode)
        )
        target = (
            reverse("trash:list")
            if row.deleted_at is not None
            else reverse("admin:media_media_change", args=[media_id])
        )
        return HttpResponseRedirect(target)
    picture = services.read_picture(media_id, mode=mode, small=small)
    response = HttpResponse(picture.data, content_type=picture.content_type)
    filename = f"{media_id}.{EXTENSIONS[ContentType(picture.content_type)]}"
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    return response


@router.get(
    "/{media_id}/file",
    url_name="media_file",
    response={200: None, 400: ErrorOut, 404: ErrorOut},
    openapi_extra={"responses": {200: {"content": dict.fromkeys(EXTENSIONS, BINARY_PICTURE)}}},
)
def original_picture(request: HttpRequest, media_id: UUID) -> HttpResponse:
    return _picture_response(request, media_id, small=False)


@router.get(
    "/{media_id}/small",
    url_name="media_small",
    response={200: None, 400: ErrorOut, 404: ErrorOut},
    openapi_extra={"responses": {200: {"content": {ContentType.WEBP: BINARY_PICTURE}}}},
)
def small_picture(request: HttpRequest, media_id: UUID) -> HttpResponse:
    return _picture_response(request, media_id, small=True)
