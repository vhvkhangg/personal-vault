"""Reject oversized image requests before CSRF or Ninja accesses the multipart body."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.urls import reverse

from apps.media import errors, services


def _kept_entry_query(request: HttpRequest) -> str:
    raw = request.GET.get("entry")
    if raw is None:
        return ""
    try:
        entry_id = UUID(raw)
    except ValueError:
        return ""
    return f"?entry={entry_id}"


class MediaUploadLimitMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_view(
        self,
        request: HttpRequest,
        view: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> HttpResponse | None:
        if request.method != "POST" or not request.user.is_authenticated:
            return None
        try:
            services.check_upload_size(int(request.META.get("CONTENT_LENGTH") or 0))
        except ValueError:
            return None  # The HTTP stack rejects malformed lengths.
        except errors.UploadTooLarge as error:
            if request.path in (reverse("api:media_add"), reverse("api-nsfw:media_add")):
                return JsonResponse({"detail": error.public_message}, status=400)
            if request.path == reverse("admin:media_media_add") and request.user.has_perm(
                "media.add_media"
            ):
                messages.error(request, error.public_message)
                return HttpResponseRedirect(f"{request.path}{_kept_entry_query(request)}")
        return None
