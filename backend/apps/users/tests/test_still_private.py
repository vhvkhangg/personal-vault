"""Whether the PIN still holds once a slow page is ready (docs/modules/sync.md → Looking into a
backup (S9a), Privacy): the lock button in another tab, the idle time and a passive request all end
it while the page is being made. The page here is a stand-in that takes its time; the real ones:
`apps/sync/tests/test_old_pages.py`."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.sessions.models import Session
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.test import Client, RequestFactory

from apps.users import selectors, services
from apps.users.middleware import PASSIVE_HEADER, PrivacyModeMiddleware
from apps.users.tests.factories import OWNER_PASSWORD, make_account
from shared.privacy import PrivacyMode, handle_as_public, request_mode, still_private

pytestmark = pytest.mark.django_db

PIN = "271828"
PAGE = "CANARY-PRIVATE page"
MINUTE = timedelta(minutes=1)


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock(services.clock.now())
    monkeypatch.setattr(services, "clock", fake)
    return fake


@pytest.fixture
def owner(clock: FakeClock) -> Client:
    """Logged in, with the PIN entered just now."""
    account = make_account()
    services.set_pin(password=OWNER_PASSWORD, new_pin=PIN, now=clock.now(), mode=PrivacyMode.PUBLIC)
    client = Client()
    client.force_login(account)
    assert client.post("/privacy/unlock/", {"pin": PIN}).status_code == 302
    return client


def _nothing() -> None:
    return


def _slow_page(
    client: Client, *, meanwhile: Callable[[], object] = _nothing, passive: bool = False
) -> HttpResponse:
    """A page that asks at its end, through the real session, login and mode middleware."""

    def view(request: HttpRequest) -> HttpResponse:
        assert request_mode(request) is PrivacyMode.PRIVATE
        meanwhile()
        return HttpResponse(PAGE) if still_private(request) else HttpResponseRedirect("/pin/")

    headers: dict[str, Any] = {PASSIVE_HEADER: "1"} if passive else {}
    request = RequestFactory().get("/admin/", headers=headers)
    key = client.session.session_key
    assert key is not None
    request.COOKIES["sessionid"] = key
    stack = SessionMiddleware(AuthenticationMiddleware(PrivacyModeMiddleware(view)))
    answer = stack(request)
    assert isinstance(answer, HttpResponse)
    return answer


def _assert_pin_page(response: HttpResponse) -> None:
    assert (response.status_code, response["Location"]) == (302, "/pin/")
    assert response.content == b""


def _last_action(client: Client) -> object:
    return SessionStore(client.session.session_key).get(selectors.LAST_ACTION_KEY)


def test_still_private_and_the_action_is_noted(owner: Client, clock: FakeClock) -> None:
    clock.current += 9 * MINUTE
    response = _slow_page(owner)
    assert (response.status_code, response.content.decode()) == (200, PAGE)
    assert _last_action(owner) == clock.current.isoformat()


def test_false_when_nobody_set_the_check() -> None:
    assert not still_private(RequestFactory().get("/"))
    assert not still_private(object())


def test_false_when_the_request_is_handled_without_the_pin(owner: Client) -> None:
    seen = []

    def view(request: HttpRequest) -> HttpResponse:
        seen.append(still_private(request))
        handle_as_public(request)
        seen.append(still_private(request))
        return HttpResponse()

    request = RequestFactory().get("/admin/")
    request.COOKIES["sessionid"] = str(owner.session.session_key)
    SessionMiddleware(AuthenticationMiddleware(PrivacyModeMiddleware(view)))(request)
    assert seen == [True, False]


@pytest.mark.parametrize("passive", [False, True])
def test_the_click_that_asked_for_the_page_counts(
    owner: Client, clock: FakeClock, passive: bool
) -> None:
    """The old limit passes while the page is made, 3 s after the click. Django saves the click
    only after the answer. A passive request is no click."""
    before = _last_action(owner)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(seconds=2)
    clicked_at = clock.current

    def three_seconds_pass() -> None:
        clock.current += timedelta(seconds=3)

    response = _slow_page(owner, meanwhile=three_seconds_pass, passive=passive)
    if passive:
        _assert_pin_page(response)
        assert _last_action(owner) == before
    else:
        assert (response.status_code, response.content.decode()) == (200, PAGE)
        assert _last_action(owner) == clicked_at.isoformat()


def _locked(stored: SessionStore, clicked_at: datetime) -> None:
    services.lock(stored)


def _unlocked_again(stored: SessionStore, clicked_at: datetime) -> None:
    stored[selectors.UNLOCKED_AT_KEY] = stored[selectors.LAST_ACTION_KEY]


def _another_process(stored: SessionStore, clicked_at: datetime) -> None:
    stored[selectors.PROCESS_KEY] = "another process"


def _unreadable(stored: SessionStore, clicked_at: datetime) -> None:
    stored[selectors.LAST_ACTION_KEY] = "no time"


def _after_now(stored: SessionStore, clicked_at: datetime) -> None:
    stored[selectors.LAST_ACTION_KEY] = (clicked_at + MINUTE).isoformat()


@pytest.mark.parametrize(
    "change", [_locked, _unlocked_again, _another_process, _unreadable, _after_now]
)
def test_the_click_counts_only_for_the_unlock_it_belongs_to(
    owner: Client, clock: FakeClock, change: Callable[[SessionStore, datetime], None]
) -> None:
    """The same row of the session, changed while the page is made: it alone decides then."""
    session = SessionStore(owner.session.session_key)  # an action one minute after the PIN
    session[selectors.LAST_ACTION_KEY] = (clock.current + MINUTE).isoformat()
    session.save()
    clock.current += MINUTE + selectors.IDLE_TIMEOUT - timedelta(seconds=2)
    clicked_at = clock.current

    def change_the_row() -> None:
        stored = SessionStore(owner.session.session_key)
        change(stored, clicked_at)
        stored.save()
        clock.current += timedelta(seconds=3)

    _assert_pin_page(_slow_page(owner, meanwhile=change_the_row))
    assert _last_action(owner) != clicked_at.isoformat()


def test_the_lock_button_in_another_tab(owner: Client, clock: FakeClock) -> None:
    clock.current += selectors.IDLE_TIMEOUT - timedelta(seconds=2)
    old_key = owner.session.session_key

    def lock_in_another_tab() -> None:
        assert owner.post("/privacy/lock/").status_code == 302

    # Without the check, the late save of the old session would be Django's 400.
    _assert_pin_page(_slow_page(owner, meanwhile=lock_in_another_tab))
    assert not Session.objects.filter(session_key=old_key).exists()
    session = SessionStore(owner.session.session_key)
    assert services.is_still_private(session, now=services.clock.now()) is False


def test_logging_out_in_another_tab(owner: Client) -> None:
    other = Client()
    other.cookies["sessionid"] = str(owner.session.session_key)
    _assert_pin_page(
        _slow_page(owner, meanwhile=lambda: other.post("/admin/logout/")),
    )
    assert not Session.objects.exists()


def test_a_page_that_itself_took_ten_minutes(owner: Client, clock: FakeClock) -> None:
    before = _last_action(owner)
    clock.current += MINUTE

    def ten_minutes_pass() -> None:
        clock.current += selectors.IDLE_TIMEOUT

    _assert_pin_page(_slow_page(owner, meanwhile=ten_minutes_pass))
    assert _last_action(owner) == before  # the old session was not saved again


def test_the_question_leaves_a_session_that_still_holds_as_it_is(owner: Client) -> None:
    session = SessionStore(owner.session.session_key)
    session["synthetic"] = 1  # a change of this request, still to be saved
    assert services.is_still_private(session, now=services.clock.now())
    assert session.modified
