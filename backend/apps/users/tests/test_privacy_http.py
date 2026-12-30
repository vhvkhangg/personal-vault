"""Privacy mode through real requests: middleware, admin header, pages and API."""

import json
from datetime import datetime, timedelta

import pytest
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.db import SessionStore
from django.template.loader import render_to_string
from django.test import Client, RequestFactory

from apps.users import selectors, services
from apps.users.tests.factories import OWNER_PASSWORD, OWNER_USERNAME, make_account
from shared.privacy import REQUEST_MODE_ATTR, PrivacyMode

PIN = "271828"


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
def owner_client(clock: FakeClock) -> Client:
    account = make_account()
    services.set_pin(password=OWNER_PASSWORD, new_pin=PIN, now=clock.now(), mode=PrivacyMode.PUBLIC)
    client = Client()
    client.force_login(account)
    return client


def unlock(client: Client) -> None:
    response = client.post("/privacy/unlock/", {"pin": PIN, "next": "/admin/"})
    assert response.status_code == 302


def status(client: Client) -> str:
    response = client.get("/api/privacy/status", headers={"X-PV-Passive": "1"})
    assert response.status_code == 200
    return str(response.json()["mode"])


# --- the admin opens after the login ------------------------------------------------


@pytest.mark.django_db
def test_admin_opens_without_the_pin(owner_client: Client) -> None:
    assert owner_client.get("/admin/").status_code == 200
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_admin_opens_before_a_pin_is_set() -> None:
    client = Client()
    client.force_login(make_account())
    assert client.get("/admin/").status_code == 200
    response = client.get("/privacy/unlock/?next=/admin/")  # "Mở NSFW"
    assert response.status_code == 302
    assert response["Location"] == "/privacy/pin/"


@pytest.mark.django_db
def test_admin_sends_a_visitor_to_the_login() -> None:
    response = Client().get("/admin/")
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")


@pytest.mark.django_db
def test_admin_opens_after_the_pin(owner_client: Client) -> None:
    unlock(owner_client)
    assert owner_client.get("/admin/").status_code == 200
    assert status(owner_client) == "PRIVATE"


@pytest.mark.django_db
def test_admin_login_page_stays_reachable() -> None:
    assert Client().get("/admin/login/").status_code == 200


@pytest.mark.django_db
def test_unlock_only_redirects_inside_admin(owner_client: Client) -> None:
    response = owner_client.post("/privacy/unlock/", {"pin": PIN, "next": "https://example.com/"})
    assert response["Location"] == "/admin/"


@pytest.mark.django_db
def test_wrong_pin_keeps_public(owner_client: Client) -> None:
    response = owner_client.post("/privacy/unlock/", {"pin": "314159", "next": "/admin/"})
    assert response.status_code == 200
    assert services.PIN_REJECTED_MESSAGE in response.content.decode()
    assert status(owner_client) == "PUBLIC"


# --- ending PRIVATE ----------------------------------------------------------------


@pytest.mark.django_db
def test_lock_page_ends_private(owner_client: Client) -> None:
    unlock(owner_client)
    response = owner_client.post("/privacy/lock/")
    assert response.status_code == 302
    assert response["Location"] == "/admin/"
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_lock_page_refuses_get(owner_client: Client) -> None:
    assert owner_client.get("/privacy/lock/").status_code == 405


@pytest.mark.django_db
def test_idle_ten_minutes_ends_private_and_passive_calls_do_not_extend(
    owner_client: Client, clock: FakeClock
) -> None:
    unlock(owner_client)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    assert status(owner_client) == "PRIVATE"  # passive: does not refresh
    clock.current += timedelta(minutes=2)
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_active_requests_extend_private(owner_client: Client, clock: FakeClock) -> None:
    unlock(owner_client)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    assert owner_client.get("/admin/").status_code == 200  # a real click
    clock.current += timedelta(minutes=2)
    assert status(owner_client) == "PRIVATE"


@pytest.mark.django_db
def test_app_restart_ends_private_even_if_clock_moves_back(
    owner_client: Client, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC

    clock.current = datetime(2026, 6, 1, 10, 5, tzinfo=UTC)
    unlock(owner_client)
    assert status(owner_client) == "PRIVATE"
    # New process starts with clock moved back to 10:03; request arrives at 10:06.
    monkeypatch.setattr(selectors, "PROCESS_ID", "new-process-after-restart")
    clock.current = datetime(2026, 6, 1, 10, 6, tzinfo=UTC)
    assert status(owner_client) == "PUBLIC"
    assert selectors.PROCESS_KEY not in owner_client.session


@pytest.mark.django_db
def test_new_admin_login_starts_public(owner_client: Client) -> None:
    unlock(owner_client)
    owner_client.post("/admin/login/", {"username": OWNER_USERNAME, "password": OWNER_PASSWORD})
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_new_api_login_starts_public(owner_client: Client) -> None:
    unlock(owner_client)
    response = owner_client.post(
        "/api/auth/login",
        data=json.dumps({"username": OWNER_USERNAME, "password": OWNER_PASSWORD}),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_logout_ends_private(owner_client: Client) -> None:
    unlock(owner_client)
    owner_client.post("/api/auth/logout")
    assert selectors.UNLOCKED_AT_KEY not in owner_client.session
    assert selectors.LAST_ACTION_KEY not in owner_client.session
    assert selectors.PROCESS_KEY not in owner_client.session


@pytest.mark.django_db
def test_lock_gives_a_new_session_so_a_request_in_flight_cannot_reopen(
    owner_client: Client,
) -> None:
    unlock(owner_client)
    stale = SessionStore(session_key=owner_client.session.session_key)
    stale.load()  # a slow request that loaded the session before the lock
    stale[selectors.LAST_ACTION_KEY] = services.clock.now().isoformat()
    owner_client.post("/privacy/lock/")
    with pytest.raises(UpdateError):
        stale.save()  # its late save fails instead of restoring the unlocked keys
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_status_polling_is_passive_even_without_the_header(
    owner_client: Client, clock: FakeClock
) -> None:
    unlock(owner_client)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    owner_client.get("/api/privacy/status")  # no header
    clock.current += timedelta(minutes=2)
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_requests_for_unknown_paths_do_not_keep_private_open(
    owner_client: Client, clock: FakeClock
) -> None:
    unlock(owner_client)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    assert owner_client.get("/favicon.ico").status_code == 404  # sent by the browser itself
    clock.current += timedelta(minutes=2)
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("headers", "after"),
    [
        ({"Sec-Fetch-Dest": "image"}, "PUBLIC"),  # a picture of a site may redirect to the app
        ({"Sec-Fetch-Dest": "document"}, "PRIVATE"),
        ({}, "PRIVATE"),
    ],
)
def test_a_page_asked_for_as_an_image_does_not_keep_private_open(
    owner_client: Client, clock: FakeClock, headers: dict[str, str], after: str
) -> None:
    unlock(owner_client)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    assert owner_client.get("/admin/", headers=headers).status_code == 200
    clock.current += timedelta(minutes=1)
    assert status(owner_client) == after


@pytest.mark.django_db
def test_idle_tabs_moving_to_the_pin_page_do_not_keep_private_open(
    owner_client: Client, clock: FakeClock
) -> None:
    unlock(owner_client)
    for _ in range(3):  # two tabs taking turns going idle
        clock.current += selectors.IDLE_TIMEOUT / 2
        assert owner_client.get("/privacy/unlock/?next=/admin/").status_code == 200
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_new_privacy_endpoints_need_csrf(clock: FakeClock) -> None:
    account = make_account()
    services.set_pin(password=OWNER_PASSWORD, new_pin=PIN, now=clock.now(), mode=PrivacyMode.PUBLIC)
    client = Client(enforce_csrf_checks=True)
    client.force_login(account)
    assert client.post("/privacy/unlock/", {"pin": PIN}).status_code == 403
    assert client.post("/privacy/lock/").status_code == 403
    assert client.post("/privacy/pin/", {}).status_code == 403
    body = json.dumps({"pin": PIN})
    unlock_api = client.post("/api/privacy/unlock", data=body, content_type="application/json")
    assert unlock_api.status_code == 403
    assert client.post("/api/privacy/lock").status_code == 403


# --- API ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_api_unlock_and_lock(owner_client: Client) -> None:
    wrong = owner_client.post(
        "/api/privacy/unlock", data=json.dumps({"pin": "314159"}), content_type="application/json"
    )
    assert wrong.status_code == 401
    assert wrong.json() == {"detail": services.PIN_REJECTED_MESSAGE}
    right = owner_client.post(
        "/api/privacy/unlock", data=json.dumps({"pin": PIN}), content_type="application/json"
    )
    assert right.status_code == 204
    assert status(owner_client) == "PRIVATE"
    assert owner_client.post("/api/privacy/lock").status_code == 204
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
def test_api_wrong_and_locked_pin_look_the_same(owner_client: Client) -> None:
    body = json.dumps({"pin": "314159"})
    first = owner_client.post("/api/privacy/unlock", data=body, content_type="application/json")
    for _ in range(services.MAX_FAILED_PINS):
        owner_client.post("/api/privacy/unlock", data=body, content_type="application/json")
    locked = owner_client.post(
        "/api/privacy/unlock", data=json.dumps({"pin": PIN}), content_type="application/json"
    )
    assert locked.status_code == first.status_code == 401
    assert locked.json() == first.json()


# --- pages and headers -------------------------------------------------------------


@pytest.mark.django_db
def test_pages_turn_off_browser_autocomplete(owner_client: Client) -> None:
    unlock(owner_client)  # the set-PIN page needs PRIVATE once a PIN exists
    for page in ("/privacy/unlock/", "/privacy/pin/"):
        response = owner_client.get(page)
        assert response.status_code == 200
        html = response.content.decode()
        assert 'autocomplete="off"' in html
        assert 'autocomplete="one-time-code"' in html  # PIN fields: never saved by browsers
        assert "location.replace" not in html  # no idle guard on the PIN pages


@pytest.mark.django_db
def test_set_pin_page_in_public_mode_asks_for_the_current_pin(owner_client: Client) -> None:
    response = owner_client.get("/privacy/pin/")
    assert response.status_code == 302
    assert response["Location"].startswith("/privacy/unlock/")
    posted = owner_client.post(
        "/privacy/pin/", {"password": OWNER_PASSWORD, "new_pin": "582047", "confirm_pin": "582047"}
    )
    assert posted.status_code == 302
    owner_client.post("/privacy/unlock/", {"pin": "582047", "next": "/admin/"})
    assert status(owner_client) == "PUBLIC"  # the PIN was not changed


@pytest.mark.django_db
def test_set_pin_page_changes_the_pin(owner_client: Client) -> None:
    unlock(owner_client)
    response = owner_client.post(
        "/privacy/pin/", {"password": OWNER_PASSWORD, "new_pin": "582047", "confirm_pin": "582047"}
    )
    assert response.status_code == 302
    assert status(owner_client) == "PUBLIC"  # the page that follows asks for the new PIN
    assert "Phần NSFW đang đóng" in owner_client.get(response["Location"]).content.decode()
    owner_client.post("/privacy/unlock/", {"pin": "582047", "next": "/admin/"})
    assert status(owner_client) == "PRIVATE"


@pytest.mark.django_db
def test_privacy_pages_need_a_login() -> None:
    response = Client().get("/privacy/unlock/")
    assert response.status_code == 302
    assert "/admin/login/" in response["Location"]


@pytest.mark.django_db
def test_logged_in_responses_are_not_cached(owner_client: Client) -> None:
    response = owner_client.get("/privacy/unlock/")
    assert "no-store" in response["Cache-Control"]
    assert "no-store" in owner_client.get("/admin/")["Cache-Control"]
    unlock(owner_client)
    assert "no-store" in owner_client.get("/admin/")["Cache-Control"]


@pytest.mark.django_db
def test_pin_page_says_what_it_opens_and_leads_home(owner_client: Client) -> None:
    page = owner_client.get("/privacy/unlock/").content.decode()
    assert "Phần NSFW đang đóng. Nhập PIN để mở." in page
    assert '<a href="/admin/">Về trang chính (không cần PIN)</a>' in page
    unlock(owner_client)
    page = owner_client.get("/privacy/unlock/").content.decode()
    assert "Phần NSFW đang đóng" not in page
    assert 'name="pin"' in page


@pytest.mark.django_db
def test_a_page_shown_after_a_post_leads_back_to_no_address(owner_client: Client) -> None:
    """Some addresses only take a POST: going "back" there after the PIN would be a 405."""
    url = "/admin/people/account/check/"
    asked = owner_client.post(url, {"text": "Kênh thử"})
    assert asked.status_code == 200
    page = asked.content.decode()
    assert '<a href="/privacy/unlock/">Mở NSFW</a>' in page
    assert "?next=" not in page
    unlock(owner_client)
    page = owner_client.post(url, {"text": "Kênh thử"}).content.decode()
    assert 'var pinPage = "/privacy/unlock/";' in page  # the idle guard goes there too


@pytest.mark.django_db
@pytest.mark.parametrize("mode", list(PrivacyMode))
def test_a_page_that_answers_a_get_too_leads_back_after_a_post(mode: PrivacyMode) -> None:
    request = RequestFactory().post("/admin/some/list/", {"q": "secret-term"})
    request.user = make_account()
    setattr(request, REQUEST_MODE_ATTR, mode)
    context = {"has_permission": True, "answers_get": True}
    page = render_to_string("admin/base_site.html", context, request=request)
    if mode is PrivacyMode.PRIVATE:
        guard = '"/privacy/unlock/" + "?next=" + encodeURIComponent(window.location.pathname);'
        assert f"var pinPage = {guard}" in page
    else:
        assert '<a href="/privacy/unlock/?next=/admin/some/list/">Mở NSFW</a>' in page
    assert "secret-term" not in page


@pytest.mark.django_db
def test_admin_header_in_public_mode_opens_nsfw(owner_client: Client) -> None:
    page = owner_client.get("/admin/users/user/?q=secret-term").content.decode()
    # The path only: a search term may hold a name.
    assert '<a href="/privacy/unlock/?next=/admin/users/user/">Mở NSFW</a>' in page
    assert "Đóng NSFW" not in page
    assert 'href="/privacy/pin/">Đổi PIN</a>' in page
    assert "location.replace" not in page  # a normal page is never taken away
    assert "X-PV-Passive" not in page
    assert '<link rel="icon" href="data:,">' in page  # no automatic favicon request
    assert "<title>Personal Vault</title>" in page


@pytest.mark.django_db
def test_admin_header_in_private_mode_closes_nsfw(owner_client: Client) -> None:
    unlock(owner_client)
    page = owner_client.get("/admin/").content.decode()
    assert 'action="/privacy/lock/"' in page
    assert "data-privacy-lock" in page
    assert "Đóng NSFW</button>" in page
    assert "Mở NSFW" not in page
    assert 'href="/privacy/pin/">Đổi PIN</a>' in page
    assert "window.pvPrivacyLeaving = true;" in page
    assert "location.replace" in page  # the idle guard runs where NSFW may show
    assert "X-PV-Passive" in page  # it asks the server: closed in another tab clears it
    assert '<link rel="icon" href="data:,">' in page
    assert "<title>Personal Vault</title>" in page


@pytest.mark.django_db
def test_admin_home_lists_no_recent_actions(owner_client: Client) -> None:
    assert 'id="recent-actions-module"' not in owner_client.get("/admin/").content.decode()
    unlock(owner_client)
    assert 'id="recent-actions-module"' not in owner_client.get("/admin/").content.decode()


# --- the password changes only with the old one --------------------------------------


@pytest.mark.django_db
def test_the_password_form_without_the_old_one_is_gone(owner_client: Client) -> None:
    account = get_user_model().objects.get()
    by_id = f"/admin/users/user/{account.pk}/password/"
    new = "another-synthetic-passphrase"
    form = {"password1": new, "password2": new, "usable_password": "true"}
    for enter_pin in (False, True):
        if enter_pin:
            unlock(owner_client)
        for response in (owner_client.get(by_id), owner_client.post(by_id, form)):
            assert response.status_code == 302
            assert response["Location"] == "/admin/password_change/"
        account.refresh_from_db()
        assert account.check_password(OWNER_PASSWORD)


@pytest.mark.django_db
def test_the_password_changes_with_the_old_one(owner_client: Client) -> None:
    account = get_user_model().objects.get()
    new = "another-synthetic-passphrase"
    form = {"old_password": "wrong", "new_password1": new, "new_password2": new}
    assert owner_client.post("/admin/password_change/", form).status_code == 200
    account.refresh_from_db()
    assert account.check_password(OWNER_PASSWORD)
    form["old_password"] = OWNER_PASSWORD
    assert owner_client.post("/admin/password_change/", form).status_code == 302
    account.refresh_from_db()
    assert account.check_password(new)


@pytest.mark.django_db
def test_wrong_old_passwords_count_like_wrong_logins(
    owner_client: Client, clock: FakeClock
) -> None:
    account = get_user_model().objects.get()
    new = "another-synthetic-passphrase"
    form = {"new_password1": new, "new_password2": new}
    answers = []
    for old in [*(f"wrong-{n}" for n in range(services.MAX_FAILED_LOGINS)), OWNER_PASSWORD]:
        response = owner_client.post("/admin/password_change/", {**form, "old_password": old})
        assert response.status_code == 200
        answers.append(response.context["form"].errors["old_password"])
    assert all(answer == answers[0] for answer in answers)  # locked looks like wrong
    account.refresh_from_db()
    assert account.check_password(OWNER_PASSWORD)
    with pytest.raises(services.LoginLocked):  # one limit for every use of the password
        services.check_not_locked(now=clock.now())
    clock.current += services.LOCK_DURATION
    unlock(owner_client)  # its own limit; the session is still logged in
    right = owner_client.post("/admin/password_change/", {**form, "old_password": OWNER_PASSWORD})
    assert right.status_code == 302


# --- the history page ------------------------------------------------------------------


@pytest.mark.django_db
def test_the_history_page_tells_what_changed_only_with_the_pin(owner_client: Client) -> None:
    unlock(owner_client)
    form = {"role": "creator", "nsfw": ""}
    assert (
        owner_client.post(
            "/admin/people/person/add/", {**form, "name": "Người CANARY-PRIVATE"}
        ).status_code
        == 302
    )
    person = LogEntry.objects.get().object_id
    history = f"/admin/people/person/{person}/history/"
    LogEntry.objects.create(
        user=get_user_model().objects.get(),
        content_type=LogEntry.objects.get().content_type,
        object_id=person,
        object_repr=str(person),
        action_flag=CHANGE,
        change_message='[{"changed": {"fields": ["NSFW", "Người sở hữu"]}}]',
    )
    page = owner_client.get(history).content.decode()
    assert "Đã thay đổi NSFW và Người sở hữu." in page
    owner_client.post("/privacy/lock/")
    page = owner_client.get(history).content.decode()
    table = page.split("<tbody>")[1].split("</tbody>")[0]
    assert "NSFW" not in table
    assert "Người sở hữu" not in table
    assert "Thêm" in table  # when, by whom and the kind of action always show
    assert "Thay đổi" in table
    assert table.count(OWNER_USERNAME) == 2


# --- X-PV-Idle header ------------------------------------------------------------------


@pytest.mark.django_db
def test_idle_header_counts_from_last_key_never_moves_back_and_click_counts_as_now(
    owner_client: Client, clock: FakeClock
) -> None:
    unlock(owner_client)
    # The idle guard script sends X-PV-Idle capped at the server's idle limit (no duplicate 600).
    from apps.users import middleware

    assert int(selectors.IDLE_TIMEOUT.total_seconds()) == middleware.MAX_IDLE_SECONDS
    admin_html = owner_client.get("/admin/").content.decode()
    assert "X-PV-Idle" in admin_html
    assert "Math.min(idleLimitSec" in admin_html

    # Last key was 50 s before the ping -> PRIVATE ends 10 minutes after the key.
    clock.current += timedelta(minutes=2)
    assert owner_client.get("/api/auth/me", HTTP_X_PV_IDLE="50").status_code == 200
    clock.current += selectors.IDLE_TIMEOUT - timedelta(seconds=51)
    assert status(owner_client) == "PRIVATE"
    clock.current += timedelta(seconds=1)
    assert status(owner_client) == "PUBLIC"

    # A late ping with an older last key never moves the timer back.
    unlock(owner_client)
    clock.current += timedelta(minutes=2)
    assert owner_client.get("/admin/").status_code == 200  # click counts as now
    clock.current += timedelta(seconds=10)
    assert owner_client.get("/api/auth/me", HTTP_X_PV_IDLE="50").status_code == 200
    clock.current += selectors.IDLE_TIMEOUT - timedelta(seconds=11)
    assert status(owner_client) == "PRIVATE"
    clock.current += timedelta(seconds=1)
    assert status(owner_client) == "PUBLIC"

    # An idle header older than unlock time also never moves last_action back (or forward).
    unlock(owner_client)
    clock.current += timedelta(seconds=10)
    assert owner_client.get("/api/auth/me", HTTP_X_PV_IDLE="600").status_code == 200
    clock.current += selectors.IDLE_TIMEOUT - timedelta(seconds=11)
    assert status(owner_client) == "PRIVATE"
    clock.current += timedelta(seconds=1)
    assert status(owner_client) == "PUBLIC"

    # A click after a lagged ping counts as now (full 10 minutes from the click).
    unlock(owner_client)
    clock.current += timedelta(minutes=2)
    assert owner_client.get("/api/auth/me", HTTP_X_PV_IDLE="50").status_code == 200
    clock.current += timedelta(seconds=5)
    assert owner_client.get("/admin/").status_code == 200
    clock.current += selectors.IDLE_TIMEOUT - timedelta(seconds=1)
    assert status(owner_client) == "PRIVATE"
    clock.current += timedelta(seconds=1)
    assert status(owner_client) == "PUBLIC"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "raw",
    [
        "",
        "abc",
        "-1",
        "-50",
        "+50",
        "50.5",
        " 50",
        "50 ",
        "601",
        "999999",
        "9" * 5000,
        "\u0665\u0660",  # Arabic-Indic digits
        "\u00b2",  # superscript 2
    ],
)
def test_bad_negative_and_huge_idle_headers_count_as_zero(
    owner_client: Client, clock: FakeClock, raw: str
) -> None:
    unlock(owner_client)
    clock.current += timedelta(minutes=2)
    assert owner_client.get("/api/auth/me", HTTP_X_PV_IDLE=raw).status_code == 200
    clock.current += selectors.IDLE_TIMEOUT - timedelta(seconds=1)
    assert status(owner_client) == "PRIVATE"
    clock.current += timedelta(seconds=1)
    assert status(owner_client) == "PUBLIC"
