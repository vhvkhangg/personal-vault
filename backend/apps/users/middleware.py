"""Decides the privacy mode of every request (docs/privacy.md → Privacy mode).

Also enforces two rules that belong to every logged-in response: Django admin opens only
in PRIVATE mode, and nothing is kept in the browser cache.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.cache import patch_cache_control

from apps.users import selectors, services
from shared.privacy import PrivacyMode

PASSIVE_HEADER = "X-PV-Passive"
# Polling endpoints that must never keep PRIVATE open.
PASSIVE_PATHS = frozenset({"/api/privacy/status"})


def _is_passive(request: HttpRequest) -> bool:
    return request.headers.get(PASSIVE_HEADER) == "1" or request.path in PASSIVE_PATHS


def _admin_gate(request: HttpRequest, mode: PrivacyMode) -> HttpResponse | None:
    """Admin reads every record directly, so it is a PRIVATE-mode tool."""
    admin_index = reverse("admin:index")
    if mode is PrivacyMode.PRIVATE or not request.path.startswith(admin_index):
        return None
    if request.path in {reverse("admin:login"), reverse("admin:logout")}:
        return None
    if not request.user.is_authenticated:
        return None  # admin sends the visitor to its login page itself
    # The path only, never the query string (admin search terms can hold names).
    query = urlencode({"next": request.path})
    return HttpResponseRedirect(f"{reverse('privacy-unlock')}?{query}")


class PrivacyModeMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        now = services.clock.now()
        mode = selectors.privacy_mode(request.session, now=now)
        if mode is PrivacyMode.PRIVATE:
            if not _is_passive(request):
                services.touch(request.session, now=now)
        else:
            services.lock(request.session)  # drop expired or stale keys
        setattr(request, selectors.REQUEST_MODE_ATTR, mode)

        response = _admin_gate(request, mode) or self.get_response(request)
        if request.user.is_authenticated:
            patch_cache_control(response, no_store=True)
        return response
