"""Decides the privacy mode of every request (docs/privacy.md → Privacy mode).

The path decides for the API: under `/api/nsfw/` (the NSFW section) a view runs only with
the PIN open; under the rest of `/api/` nothing NSFW ever shows, PIN or not. Every other
page (the admin, the PIN pages) follows the session.

An answer made with the PIN is sent only if the PIN still holds when it is ready: it may have
ended meanwhile, by the lock in another tab or after 10 minutes. This is the one place that asks.

Also keeps every logged-in response out of the browser cache.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import timedelta
from urllib.parse import urljoin, urlsplit

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.template.response import TemplateResponse
from django.urls import Resolver404, resolve, reverse
from django.utils.cache import patch_cache_control

from apps.users import selectors, services
from shared.privacy import (
    NSFW_ONLY_ATTR,
    REQUEST_MODE_ATTR,
    STILL_PRIVATE_ATTR,
    PrivacyMode,
    request_mode,
    still_private,
)

PASSIVE_HEADER = "X-PV-Passive"
IDLE_HEADER = "X-PV-Idle"
MAX_IDLE_SECONDS = int(selectors.IDLE_TIMEOUT.total_seconds())
_MAX_IDLE_DIGITS = len(str(MAX_IDLE_SECONDS))
API_PATH = "/api/"
NSFW_PATH = "/api/nsfw/"
# The one answer (403) of the NSFW section without the PIN, whatever was asked.
SECTION_CLOSED = "Nhập PIN để mở phần NSFW."
NOT_LOGGED_IN = "Unauthorized"  # as the API answers any request without a login
PASSIVE_VIEWS = frozenset(
    f"{namespace}:{name}"
    for namespace in ("api", "api-nsfw")
    for name in ("privacy_status", "media_small", "media_check")
)
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)  # a UUID


def _idle_seconds(request: HttpRequest) -> int:
    raw = request.headers.get(IDLE_HEADER)
    if not raw or not (raw.isascii() and raw.isdigit()):
        return 0
    stripped = raw.lstrip("0") or "0"
    if len(stripped) > _MAX_IDLE_DIGITS:
        return 0
    seconds = int(stripped)
    return seconds if seconds <= MAX_IDLE_SECONDS else 0


def _is_passive(request: HttpRequest) -> bool:
    """Requests that are not a user action and must never keep PRIVATE open: polling
    (status, thumbnails, or anything sending the header), the PIN page shown by the idle guard
    (otherwise two idle tabs keep each other alive), paths that match no page, such
    as the browser's own `/favicon.ico` request, and anything the browser loads as an image: it
    does so by itself, and the site of a news picture may lead it to any page of the app, late."""
    if request.headers.get(PASSIVE_HEADER) == "1":
        return True
    if request.headers.get("Sec-Fetch-Dest", "").strip().lower() == "image":
        return True
    if request.method == "GET" and request.path == reverse("privacy-unlock"):
        return True
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return True
    # A POST to one of them is a click: the check of the pictures starts where its state is asked.
    return match.view_name in PASSIVE_VIEWS and request.method != "POST"


def _without_new_id(path: str, *, asked: str) -> str:
    """`path`, or when it holds an id that the `asked` path did not (an entry just added), the
    list where that entry stands; "" when no list comes before the id."""
    new_id = next((found for found in _ID.finditer(path) if found[0] not in asked), None)
    if new_id is None:
        return path
    before = path[: new_id.start()]
    try:
        is_list = resolve(before).view_name.endswith("_changelist")
    except Resolver404:
        is_list = False
    return before if is_list else ""


def _way_back(request: HttpRequest, dropped: HttpResponse) -> str:
    """Where the PIN page leads when the PIN ended before `dropped` was sent; "" is the admin
    home. Never with a query, which can hold a searched name, nor an id the request did not hold."""
    if request.method in ("GET", "HEAD"):
        # Whatever the answer was: another way back would tell whether the record exists.
        return request.path
    if dropped.has_header("Location"):
        # What was posted is done: on to where that led, so it is not done twice.
        return _without_new_id(
            urlsplit(urljoin(request.path, dropped["Location"])).path, asked=request.path
        )
    if isinstance(dropped, TemplateResponse) and (dropped.context_data or {}).get("answers_get"):
        return request.path
    return ""  # the address may answer nothing but a POST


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
                services.touch(request.session, now=now - timedelta(seconds=_idle_seconds(request)))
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
        setattr(
            request,
            STILL_PRIVATE_ATTR,
            lambda: (
                request_mode(request) is PrivacyMode.PRIVATE
                and services.is_still_private(request.session, now=services.clock.now())
            ),
        )

        own_key = request.session.session_key
        response = self.get_response(request)
        if request_mode(request) is not PrivacyMode.PRIVATE:
            return response
        if request.session.session_key != own_key:
            # The lock button, a new password or PIN: they only lead on to a fixed page. A "no"
            # would also keep the new key from the browser: the owner logged out. (A logout is
            # handled as public, see `users/apps.py`.)
            return response
        if response.streaming:
            raise TypeError("a streaming answer is made after the PIN was asked about")
        if still_private(request):
            return response
        # The renewed CSRF cookie would tell that the dropped page had a form.
        request.META.pop("CSRF_COOKIE_NEEDS_UPDATE", None)
        if in_section:
            return JsonResponse({"detail": SECTION_CLOSED}, status=403)
        return HttpResponseRedirect(services.pin_page_address(_way_back(request, response)))
