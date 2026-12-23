"""Decides the privacy mode of every request (docs/privacy.md → Privacy mode).

Also keeps every logged-in response out of the browser cache.
"""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse
from django.urls import Resolver404, resolve, reverse
from django.utils.cache import patch_cache_control

from apps.users import selectors, services
from shared.privacy import REQUEST_MODE_ATTR, PrivacyMode

PASSIVE_HEADER = "X-PV-Passive"


def _is_passive(request: HttpRequest) -> bool:
    """Requests that are not a user action and must never keep PRIVATE open: polling
    (status, thumbnails, or anything sending the header), the PIN page shown by the idle guard
    (otherwise two idle tabs keep each other alive), and paths that match no page, such
    as the browser's own `/favicon.ico` request."""
    if request.headers.get(PASSIVE_HEADER) == "1":
        return True
    if request.path == reverse("api:privacy_status"):
        return True
    if request.method == "GET" and request.path == reverse("privacy-unlock"):
        return True
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return True
    return match.view_name == "api:media_small"


class PrivacyModeMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        now = services.clock.now()
        mode = PrivacyMode.PUBLIC
        if request.user.is_authenticated:  # e.g. a session whose password hash went stale
            mode = selectors.privacy_mode(request.session, now=now)
        if mode is PrivacyMode.PRIVATE:
            if not _is_passive(request):
                services.touch(request.session, now=now)
        else:
            services.lock(request.session)  # drop expired or stale keys
        setattr(request, REQUEST_MODE_ATTR, mode)

        response = self.get_response(request)
        if request.user.is_authenticated:
            patch_cache_control(response, no_store=True)
        return response
