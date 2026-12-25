"""Nothing made with the PIN leaves after the PIN ended (docs/privacy.md → Mode of a request,
"Asked again"): the lock or a logout in another tab, the idle time and a passive request all end it
while an answer is being made. The view here is a stand-in behind the app's real middleware; the
real pages are tested in the apps that own them."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any, ClassVar
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.contrib import messages
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import connection
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.template import engines
from django.template.response import TemplateResponse
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import include, path
from pytest_django.fixtures import Settings

from apps.collection.tests.factories import make_collection
from apps.fiction.models import Fiction, FictionFormat
from apps.users import selectors, services
from apps.users.middleware import PASSIVE_HEADER
from shared.privacy import PrivacyMode, handle_as_public, request_mode, still_private
from tests.helpers import (
    OWNER_PASSWORD,
    OWNER_USERNAME,
    assert_pin_page,
    lock_in_another_tab,
    make_owner_client,
    unlock,
    while_answering,
)

pytestmark = pytest.mark.django_db

CANARY = "CANARY-PRIVATE"
PAGE = f"{CANARY} page"
MINUTE = timedelta(minutes=1)
X, Y = "/admin/x/", "/admin/y/"
SECTION, NORMAL_API = "/api/nsfw/x/", "/api/x/"
ASKED_ID = "01a21afd-4d77-7357-b526-cc329088ca3b"  # fixed: they are part of test names
NEW_ID = "01a21afd-4d78-7c0e-9a41-5f0b7d2e6c19"
KEEP = f"{X}{ASKED_ID}/keep/"
STORIES = "/admin/fiction/fiction/"
PIN_PAGE = "/privacy/unlock/"
CLOSED = {"detail": "Nhập PIN để mở phần NSFW."}
STORAGES = ("PinFallbackStorage", "PinSessionStorage")

View = Callable[[HttpRequest], HttpResponseBase]


class _StandIn:
    view: ClassVar[View]


def _stand_in(request: HttpRequest) -> HttpResponseBase:
    return _StandIn.view(request)


urlpatterns = [
    *(path(address.removeprefix("/"), _stand_in) for address in (X, KEEP, SECTION, NORMAL_API)),
    path("", include("config.urls")),
]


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
def visitor(clock: FakeClock, settings: Settings) -> Client:
    """Logged in, without the PIN. A view that fails is answered as in real use."""
    settings.ROOT_URLCONF = __name__
    client = make_owner_client()
    client.raise_request_exception = False
    return client


@pytest.fixture
def owner(visitor: Client) -> Client:
    """Logged in, with the PIN entered just now."""
    unlock(visitor)
    return visitor


def _nothing() -> None:
    return


def _page(request: HttpRequest) -> HttpResponse:
    return HttpResponse(PAGE)


def _ask(
    client: Client,
    url: str = X,
    *,
    view: View = _page,
    meanwhile: Callable[[], object] = _nothing,
    method: str = "GET",
    passive: bool = False,
) -> Any:
    """The answer of `view`; `meanwhile` happens when it is ready."""

    def slow(request: HttpRequest) -> HttpResponseBase:
        try:
            return view(request)
        finally:
            meanwhile()

    _StandIn.view = slow
    headers = {PASSIVE_HEADER: "1"} if passive else {}
    return client.generic(method, url, headers=headers)


def _last_action(client: Client) -> object:
    return SessionStore(client.session.session_key).get(selectors.LAST_ACTION_KEY)


# --- every end, every answer ------------------------------------------------------------


def _log_out_in_another_tab(client: Client) -> None:
    other = Client()
    other.cookies["sessionid"] = str(client.session.session_key)
    assert other.post("/admin/logout/").status_code == 200


def _not_found(request: HttpRequest) -> HttpResponse:
    raise Http404(PAGE)


def _fails(request: HttpRequest) -> HttpResponse:
    raise RuntimeError(PAGE)


def _leads_on(request: HttpRequest) -> HttpResponse:
    messages.success(request, PAGE)
    return HttpResponseRedirect(f"{Y}?q={CANARY}")


def _download(request: HttpRequest) -> HttpResponse:
    response = HttpResponse(PAGE, content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{CANARY}.csv"'
    response.set_cookie("leak", CANARY)
    return response


ANSWERS: dict[str, tuple[View, int]] = {
    "page": (_page, 200),
    "404": (_not_found, 404),
    "500": (_fails, 500),
    "redirect with a message": (_leads_on, 302),
    "download": (_download, 200),
}
ENDS = ("lock", "logout", "ten minutes", "passive")


def _assert_closed(response: Any, url: str) -> None:
    if url == SECTION:
        assert (response.status_code, response.json()) == (403, CLOSED)
        assert "no-store" in response["Cache-Control"]
        assert CANARY not in f"{response.serialize_headers()!r}{response.cookies}"
    else:
        assert_pin_page(response, back_to=url)
    assert "Content-Disposition" not in response
    assert not {"leak", "messages", "sessionid"} & set(response.cookies)


@pytest.mark.parametrize("url", [X, SECTION])
@pytest.mark.parametrize("answer", ANSWERS)
@pytest.mark.parametrize("end", ENDS)
def test_nothing_is_sent_once_the_pin_ended(
    owner: Client, clock: FakeClock, end: str, answer: str, url: str
) -> None:
    before, old_key = _last_action(owner), str(owner.session.session_key)
    clock.current += MINUTE
    if end == "passive":  # no click: the time runs on from the unlock
        clock.current += selectors.IDLE_TIMEOUT - 2 * MINUTE

    def ends() -> None:
        match end:
            case "lock":
                lock_in_another_tab(owner)
            case "logout":
                _log_out_in_another_tab(owner)
            case "ten minutes":
                clock.current += selectors.IDLE_TIMEOUT
            case _:
                clock.current += MINUTE

    view, _ = ANSWERS[answer]
    response = _ask(owner, url, view=view, meanwhile=ends, passive=end == "passive")

    _assert_closed(response, url)
    if end in ("lock", "logout"):
        assert not Session.objects.filter(session_key=old_key).exists()
    else:  # the old session was not saved again
        assert SessionStore(old_key)[selectors.LAST_ACTION_KEY] == before
    assert owner.get("/api/nsfw/fiction").status_code in (401, 403)


@pytest.mark.parametrize("url", [X, SECTION])
@pytest.mark.parametrize("answer", ANSWERS)
def test_while_the_pin_holds_the_answer_is_sent_as_it_is(
    owner: Client, clock: FakeClock, answer: str, url: str
) -> None:
    clock.current += 9 * MINUTE
    view, status = ANSWERS[answer]
    response = _ask(owner, url, view=view)
    assert response.status_code == status
    if answer in ("page", "download"):
        assert response.content.decode() == PAGE
    if answer == "download":
        assert CANARY in response["Content-Disposition"]
        assert response.cookies["leak"].value == CANARY
    if answer == "redirect with a message":
        assert response["Location"] == f"{Y}?q={CANARY}"
        assert "messages" in response.cookies
    if status < 500:  # Django saves no session for these
        assert _last_action(owner) == clock.current.isoformat()


# --- which click counts -----------------------------------------------------------------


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

    response = _ask(owner, meanwhile=three_seconds_pass, passive=passive)
    if passive:
        _assert_closed(response, X)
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

    _assert_closed(_ask(owner, meanwhile=change_the_row), X)
    assert _last_action(owner) != clicked_at.isoformat()


def test_the_question_leaves_a_session_that_still_holds_as_it_is(owner: Client) -> None:
    session = SessionStore(owner.session.session_key)
    session["synthetic"] = 1  # a change of this request, still to be saved
    assert services.is_still_private(session, now=services.clock.now())
    assert session.modified


# --- the way back from the PIN page ------------------------------------------------------


def _to(location: str) -> View:
    return lambda request: HttpResponseRedirect(location)


def _template(context: dict[str, object] | None) -> View:
    def view(request: HttpRequest) -> HttpResponse:
        template: Any = engines["django"].from_string(PAGE)
        return TemplateResponse(request, template, context)

    return view


@pytest.mark.parametrize(
    ("method", "view", "back_to"),
    [
        ("GET", _page, X),
        ("HEAD", _page, X),
        ("GET", _to(f"{Y}?q={CANARY}"), X),  # another way back would tell what was found
        ("GET", _not_found, X),
        ("POST", _page, None),
        ("POST", _fails, None),
        ("POST", _template(None), None),
        ("POST", _template({"answers_get": False}), None),
        ("POST", _template({"answers_get": True}), X),
        ("POST", _to(f"{Y}?q={CANARY}"), Y),  # it was saved: on to where the save led
        ("POST", _to(f"../y/?q={CANARY}"), Y),
        ("POST", _to(f"?q={CANARY}"), X),
        ("POST", _to(f"http://testserver{Y}?q={CANARY}#{CANARY}"), Y),
    ],
)
def test_the_way_back_holds_no_query(
    owner: Client, clock: FakeClock, method: str, view: View, back_to: str | None
) -> None:
    def ten_minutes_pass() -> None:
        clock.current += selectors.IDLE_TIMEOUT

    asked = f"{X}?q={CANARY}"
    response = _ask(owner, asked, view=view, method=method, meanwhile=ten_minutes_pass)
    if back_to is None:  # the address may answer nothing but a POST
        assert (response.status_code, response["Location"]) == (302, PIN_PAGE)
    else:
        assert_pin_page(response, back_to=back_to)
    home = owner.get(response["Location"]).context["next"]
    assert home == (back_to or "/admin/")


@pytest.mark.parametrize(
    ("asked", "led_to", "back_to"),
    [
        (KEEP, f"{X}{ASKED_ID}/change/", f"{X}{ASKED_ID}/change/"),  # the browser held this id
        (X, f"{STORIES}{NEW_ID}/change/", STORIES),  # the new entry stands in its list
        (KEEP, f"{STORIES}{NEW_ID}/change/", STORIES),
        (X, f"/admin/assistant/chunk/answer/{NEW_ID}/", None),  # no list before the id
        (KEEP, f"{X}{ASKED_ID}/{NEW_ID}/", None),
        (X, f"/nowhere/{NEW_ID}/", None),
    ],
)
def test_the_way_back_holds_no_id_the_request_did_not_hold(
    owner: Client, clock: FakeClock, asked: str, led_to: str, back_to: str | None
) -> None:
    def ten_minutes_pass() -> None:
        clock.current += selectors.IDLE_TIMEOUT

    response = _ask(owner, asked, view=_to(led_to), method="POST", meanwhile=ten_minutes_pass)
    if back_to is None:
        assert (response.status_code, response["Location"]) == (302, PIN_PAGE)
    else:
        assert_pin_page(response, back_to=back_to)


def test_an_nsfw_entry_added_to_edit_further_as_the_pin_ended_leads_to_its_list(
    owner: Client, pin_ends: Callable[[Client], None]
) -> None:
    form = {"name": PAGE, "format": FictionFormat.TEXT, "nsfw": "on", "_continue": "1"}
    pin_ends(owner)
    response = owner.post(f"{STORIES}add/", form)
    assert_pin_page(response, back_to=STORIES)
    story = Fiction.objects.get()  # saved, and once
    assert story.nsfw
    assert str(story.pk) not in f"{response.headers}{response.cookies}"  # the body is empty
    unlock(owner)
    assert str(story.pk) in owner.get(STORIES).content.decode()


def test_an_nsfw_entry_and_an_unknown_id_give_the_same_answer(
    owner: Client, pin_ends: Callable[[Client], None]
) -> None:
    """Django leads from an unknown id to the admin home, with a message that holds the id."""
    hidden = f"/admin/collection/collection/{make_collection(PAGE, nsfw=True).pk}/change/"
    unknown = f"/admin/collection/collection/{uuid4()}/change/"
    assert CANARY in owner.get(hidden).content.decode()
    assert owner.get(unknown)["Location"] == "/admin/"

    for url in (hidden, unknown):
        unlock(owner)
        pin_ends(owner)
        response = owner.get(url)
        assert_pin_page(response, back_to=url)
        assert not response.cookies
        assert set(response.headers) == {
            "Content-Type", "Location", "Cache-Control", "Vary", "Content-Length",
            "X-Content-Type-Options", "Referrer-Policy", "Cross-Origin-Opener-Policy",
        }  # fmt: skip


# --- answers that are not asked about ----------------------------------------------------


def _streams(request: HttpRequest) -> StreamingHttpResponse:
    return StreamingHttpResponse([PAGE])


@pytest.mark.parametrize("url", [X, SECTION])
def test_an_answer_made_while_it_is_sent_is_refused_with_the_pin(owner: Client, url: str) -> None:
    response = _ask(owner, url, view=_streams)
    assert response.status_code == 500
    assert CANARY not in response.content.decode()
    owner.raise_request_exception = True
    with pytest.raises(TypeError, match="streaming"):
        _ask(owner, url, view=_streams)


def test_an_answer_made_while_it_is_sent_goes_out_without_the_pin(visitor: Client) -> None:
    response = _ask(visitor, view=_streams)
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == PAGE.encode()


def test_a_form_handled_as_public_is_answered_as_it_is(owner: Client, clock: FakeClock) -> None:
    def view(request: HttpRequest) -> HttpResponse:
        assert request_mode(request) is PrivacyMode.PRIVATE
        handle_as_public(request)
        return HttpResponse("a page without NSFW")

    def ten_minutes_pass() -> None:
        clock.current += selectors.IDLE_TIMEOUT

    response = _ask(owner, view=view, meanwhile=ten_minutes_pass, method="POST")
    assert (response.status_code, response.content) == (200, b"a page without NSFW")


@pytest.mark.parametrize(
    ("url", "with_pin", "reads"),
    [
        (X, False, 1),
        (NORMAL_API, False, 1),
        (NORMAL_API, True, 1),
        (X, True, 2),
        (SECTION, True, 2),
    ],
)
def test_the_session_is_read_again_only_for_an_answer_made_with_the_pin(
    visitor: Client, url: str, with_pin: bool, reads: int
) -> None:
    if with_pin:
        unlock(visitor)
    with CaptureQueriesContext(connection) as queries:
        assert _ask(visitor, url).status_code == 200
    asked = [query["sql"] for query in queries if 'FROM "django_session"' in query["sql"]]
    assert len(asked) == reads


# --- messages ----------------------------------------------------------------------------


@pytest.fixture(params=STORAGES)
def storage(request: pytest.FixtureRequest, settings: Settings) -> None:
    """The app's own storage, and that of a try run."""
    settings.MESSAGE_STORAGE = f"apps.users.message_storage.{request.param}"


def _saves(request: HttpRequest) -> HttpResponse:
    messages.success(request, f"{PAGE} saved")
    return HttpResponseRedirect("/admin/")


@pytest.mark.usefixtures("storage")
def test_a_message_of_the_dropped_answer_is_gone(owner: Client) -> None:
    response = _ask(owner, view=_saves, meanwhile=lambda: lock_in_another_tab(owner))
    _assert_closed(response, X)
    assert CANARY not in owner.get(response["Location"]).content.decode()
    unlock(owner)
    assert CANARY not in owner.get("/admin/").content.decode()


@pytest.mark.usefixtures("storage")
def test_a_message_made_with_the_pin_does_not_show_without_it(
    owner: Client, pin_ends: Callable[[Client], None]
) -> None:
    """The page that would show it is dropped, so it is still kept when the PIN page comes."""
    assert _ask(owner, view=_saves, method="POST").status_code == 302
    pin_ends(owner)
    dropped = owner.get("/admin/")
    assert_pin_page(dropped, back_to="/admin/")
    for url in (dropped["Location"], "/admin/"):
        page = owner.get(url)
        assert page.status_code == 200
        assert CANARY not in page.content.decode()
        assert list(page.context["messages"]) == []
        assert '<ul class="messagelist">' not in page.content.decode()


@pytest.mark.usefixtures("storage")
def test_the_page_after_a_logout_shows_no_message_made_with_the_pin(owner: Client) -> None:
    """Logged out before the page that would show it: Django draws that page itself."""
    assert _ask(owner, view=_saves, method="POST").status_code == 302
    page = owner.post("/admin/logout/")
    assert page.status_code == 200
    assert CANARY not in page.content.decode()
    assert "messagelist" not in page.content.decode()


def test_a_message_too_long_for_the_cookie_does_not_show_without_the_pin(
    owner: Client, settings: Settings, pin_ends: Callable[[Client], None]
) -> None:
    settings.MESSAGE_STORAGE = "apps.users.message_storage.PinFallbackStorage"
    # Hashes hardly compress, so this stays over the 2 KB a cookie may hold.
    long = " ".join([CANARY, *(sha256(bytes([n])).hexdigest() for n in range(100))])

    def view(request: HttpRequest) -> HttpResponse:
        messages.success(request, long)
        return HttpResponseRedirect("/admin/")

    assert _ask(owner, view=view, method="POST").status_code == 302
    assert CANARY in owner.session["_messages"]
    pin_ends(owner)
    dropped = owner.get("/admin/")
    assert_pin_page(dropped, back_to="/admin/")
    assert CANARY in owner.session["_messages"]  # still kept
    for url in (dropped["Location"], "/admin/"):
        page = owner.get(url)
        assert page.status_code == 200
        assert CANARY not in page.content.decode()


@pytest.mark.usefixtures("storage")
def test_a_message_made_with_the_pin_shows_with_it_once(owner: Client) -> None:
    assert _ask(owner, view=_saves, method="POST").status_code == 302
    assert f"{PAGE} saved</li>" in owner.get("/admin/").content.decode()
    assert CANARY not in owner.get("/admin/").content.decode()


@pytest.mark.usefixtures("storage")
@pytest.mark.parametrize("opens_pin", [False, True])
def test_a_message_made_without_the_pin_shows_as_before(visitor: Client, opens_pin: bool) -> None:
    def view(request: HttpRequest) -> HttpResponse:
        messages.success(request, "Đã lưu mục thường.", extra_tags="synthetic")
        return HttpResponseRedirect("/admin/")

    assert _ask(visitor, view=view, method="POST").status_code == 302
    if opens_pin:
        unlock(visitor)
    shown = '<li class="synthetic success">Đã lưu mục thường.</li>'
    assert shown in visitor.get("/admin/").content.decode()
    assert shown not in visitor.get("/admin/").content.decode()


@pytest.mark.usefixtures("storage")
def test_a_message_queued_with_the_pin_is_left_out_of_a_page_handled_as_public(
    owner: Client,
) -> None:
    seen: list[str] = []

    def view(request: HttpRequest) -> HttpResponse:
        messages.success(request, PAGE)
        handle_as_public(request)
        messages.success(request, "normal")
        seen.extend(str(message) for message in messages.get_messages(request))
        return HttpResponse()

    assert _ask(owner, view=view, method="POST").status_code == 200
    assert seen == ["normal"]


# --- requests that end the PIN themselves ------------------------------------------------

NEW_PIN, NEW_PASSWORD = "582047", "another-synthetic-passphrase"
LOGIN = {"username": OWNER_USERNAME, "password": OWNER_PASSWORD}


@pytest.mark.parametrize(
    ("url", "form", "status", "location"),
    [
        ("/privacy/lock/", {}, 302, "/admin/"),
        ("/api/nsfw/privacy/lock", None, 204, None),
        ("/admin/logout/", {}, 200, None),
        ("/api/nsfw/auth/logout", None, 204, None),
        ("/api/nsfw/auth/login", LOGIN, 200, None),
        (
            "/privacy/pin/",
            {"password": OWNER_PASSWORD, "new_pin": NEW_PIN, "confirm_pin": NEW_PIN},
            302,
            PIN_PAGE,
        ),
    ],
)
def test_a_request_that_ends_the_pin_is_answered_as_before(
    owner: Client, url: str, form: dict[str, str] | None, status: int, location: str | None
) -> None:
    if url.startswith("/api/"):
        response = owner.post(url, json.dumps(form), content_type="application/json")
    else:
        response = owner.post(url, form)
    assert (response.status_code, response.get("Location")) == (status, location)
    logged_out = url.endswith(("/logout/", "/logout"))
    assert owner.get("/api/nsfw/fiction").status_code == (401 if logged_out else 403)


@pytest.mark.parametrize("minutes", [0, 10])
def test_after_a_new_password_the_owner_is_still_logged_in(
    owner: Client, clock: FakeClock, minutes: int
) -> None:
    """Also when the time of the PIN passes while the password is changed."""

    def time_passes() -> None:
        clock.current += minutes * MINUTE

    while_answering(owner, time_passes)
    form = {
        "old_password": OWNER_PASSWORD,
        "new_password1": NEW_PASSWORD,
        "new_password2": NEW_PASSWORD,
    }
    response = owner.post("/admin/password_change/", form)
    assert (response.status_code, response["Location"]) == (302, "/admin/password_change/done/")
    assert owner.get(response["Location"]).status_code == 200
    assert owner.get("/api/nsfw/fiction").status_code == (403 if minutes else 200)


def test_the_address_of_the_pin_page() -> None:
    assert services.pin_page_address() == PIN_PAGE
    assert services.pin_page_address(X) == f"{PIN_PAGE}?{urlencode({'next': X})}"


def test_still_private_helper_is_false_without_the_middleware(
    owner: Client, clock: FakeClock
) -> None:
    assert still_private(RequestFactory().get("/")) is False
    assert still_private(object()) is False

    seen: list[bool] = []

    def check(request: HttpRequest) -> HttpResponse:
        seen.append(still_private(request))
        lock_in_another_tab(owner)
        seen.append(still_private(request))
        return HttpResponse("ok")

    _StandIn.view = check
    assert owner.get(X).status_code == 302
    assert seen == [True, False]
