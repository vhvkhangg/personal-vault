"""Privacy mode through real requests: middleware, admin gate, pages and API."""

import json
from datetime import datetime, timedelta

import pytest
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.backends.db import SessionStore
from django.test import Client

from apps.users import selectors, services
from apps.users.tests.factories import OWNER_PASSWORD, OWNER_USERNAME, make_account
from shared.privacy import PrivacyMode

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


# --- admin gate --------------------------------------------------------------------


@pytest.mark.django_db
def test_admin_asks_for_the_pin_in_public_mode(owner_client: Client) -> None:
    response = owner_client.get("/admin/")
    assert response.status_code == 302
    assert response["Location"].startswith("/privacy/unlock/")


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
    assert status(owner_client) == "PUBLIC"
    assert owner_client.get("/admin/").status_code == 302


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
    owner_client.post("/privacy/lock/")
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
    assert "no-store" in owner_client.get("/admin/")["Cache-Control"]  # the gate's redirect
    unlock(owner_client)
    assert "no-store" in owner_client.get("/admin/")["Cache-Control"]


@pytest.mark.django_db
def test_admin_header_has_the_lock_button(owner_client: Client) -> None:
    unlock(owner_client)
    page = owner_client.get("/admin/").content.decode()
    assert 'action="/privacy/lock/"' in page
    assert "location.replace" in page  # the idle guard runs on admin pages
    assert "X-PV-Passive" in page  # it asks the server, so Khóa in another tab clears it
    assert '<link rel="icon" href="data:,">' in page  # no automatic favicon request
    assert "<title>Personal Vault</title>" in page
