from uuid import UUID

from django.http import HttpRequest, HttpResponse
from ninja import File, Form, Router, Status, UploadedFile

from apps.media import selectors, services
from apps.media.models import ContentType, Media
from apps.media.schemas import MediaErrorOut, MediaOut, MediaPatch
from apps.vault.schemas import ErrorOut
from shared.privacy import PrivacyMode, request_mode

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
    private: Form[bool] = False,
) -> Status[list[Media]]:
    return Status(
        201,
        services.add_media(entry, mode=request_mode(request), files=files or [], private=private),
    )


@router.patch("/{media_id}", response={200: MediaOut, 204: None, 400: ErrorOut, 404: ErrorOut})
def change_media(request: HttpRequest, media_id: UUID, payload: MediaPatch) -> Status[Media | None]:
    mode = request_mode(request)
    row = services.change_media(
        media_id, mode=mode, primary=payload.is_primary, private=payload.is_private
    )
    if mode is not PrivacyMode.PRIVATE and row.is_private:
        return Status(204, None)
    return Status(200, row)


@router.delete("/{media_id}", response={204: None, 404: ErrorOut})
def delete_media(request: HttpRequest, media_id: UUID) -> Status[None]:
    services.delete_media(media_id, mode=request_mode(request))
    return Status(204, None)


def _picture_response(media_id: UUID, picture: services.Picture) -> HttpResponse:
    response = HttpResponse(picture.data, content_type=picture.content_type)
    filename = f"{media_id}.{EXTENSIONS[ContentType(picture.content_type)]}"
    response["Content-Disposition"] = f'inline; filename="{filename}"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "no-store"
    return response


@router.get(
    "/{media_id}/file",
    response={200: None, 400: ErrorOut, 404: ErrorOut},
    openapi_extra={"responses": {200: {"content": dict.fromkeys(EXTENSIONS, BINARY_PICTURE)}}},
)
def original_picture(request: HttpRequest, media_id: UUID) -> HttpResponse:
    return _picture_response(
        media_id, services.read_picture(media_id, mode=request_mode(request), small=False)
    )


@router.get(
    "/{media_id}/small",
    url_name="media_small",
    response={200: None, 400: ErrorOut, 404: ErrorOut},
    openapi_extra={"responses": {200: {"content": {ContentType.WEBP: BINARY_PICTURE}}}},
)
def small_picture(request: HttpRequest, media_id: UUID) -> HttpResponse:
    return _picture_response(
        media_id, services.read_picture(media_id, mode=request_mode(request), small=True)
    )
