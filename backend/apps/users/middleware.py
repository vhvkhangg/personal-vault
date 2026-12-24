"""Decides the privacy mode of every request (docs/privacy.md → Privacy mode).

The path decides for the API: under `/api/nsfw/` (the NSFW section) a view runs only with
the PIN open; under the rest of `/api/` nothing NSFW ever shows, PIN or not. Every other
page (the admin, the PIN pages) follows the session.

Also keeps every logged-in response out of the browser cache.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import Resolver404, resolve, reverse
from django.utils.cache import patch_cache_control

from apps.users import selectors, services
from shared.privacy import NSFW_ONLY_ATTR, REQUEST_MODE_ATTR, STILL_PRIVATE_ATTR, PrivacyMode

PASSIVE_HEADER = "X-PV-Passive"
API_PATH = "/api/"
NSFW_PATH = "/api/nsfw/"
SECTION_CLOSED = "Nhập PIN để mở phần NSFW."
NOT_LOGGED_IN = "Unauthorized"  # as the API answers any request without a login
PASSIVE_VIEWS = frozenset(
    f"{namespace}:{name}"
    for namespace in ("api", "api-nsfw")
    for name in ("privacy_status", "media_small")
)


def _is_passive(request: HttpRequest) -> bool:
    """Requests that are not a user action and must never keep PRIVATE open: polling
    (status, thumbnails, or anything sending the header), the PIN page shown by the idle guard
    (otherwise two idle tabs keep each other alive), and paths that match no page, such
    as the browser's own `/favicon.ico` request."""
    if request.headers.get(PASSIVE_HEADER) == "1":
        return True
    if request.method == "GET" and request.path == reverse("privacy-unlock"):
        return True
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return True
    return match.view_name in PASSIVE_VIEWS


class PrivacyModeMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        now = services.clock.now()
        session_mode = PrivacyMode.PUBLIC
        if request.user.is_authenticated:  # e.g. a session whose password hash went stale
            session_mode = selectors.privacy_mode(request.session, now=now)
        if session_mode is PrivacyMode.PRIVATE:
            if not _is_passive(request):
                services.touch(request.session, now=now)
        else:
            services.lock(request.session)  # drop expired or stale keys

        response = self._answer(request, session_mode)
        if request.user.is_authenticated:
            patch_cache_control(response, no_store=True)
        return response

    def _answer(self, request: HttpRequest, session_mode: PrivacyMode) -> HttpResponse:
        in_section = request.path_info.startswith(NSFW_PATH)
        if in_section and not request.user.is_authenticated:
            return JsonResponse({"detail": NOT_LOGGED_IN}, status=401)
        if in_section and session_mode is not PrivacyMode.PRIVATE:
            # Before any view: the same answer for every path, known or not.
            return JsonResponse({"detail": SECTION_CLOSED}, status=403)
        normal_api = request.path_info.startswith(API_PATH) and not in_section
        mode = PrivacyMode.PUBLIC if normal_api else session_mode
        setattr(request, REQUEST_MODE_ATTR, mode)
        setattr(request, NSFW_ONLY_ATTR, in_section)

        def is_still_private() -> bool:
            return services.is_still_private(request.session, now=services.clock.now())

        setattr(request, STILL_PRIVATE_ATTR, is_still_private)
        return self.get_response(request)
