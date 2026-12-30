"""The path decides between the normal API and the NSFW section (docs/privacy.md)."""

import json
from datetime import datetime, timedelta

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory
from django.urls import resolve, reverse

from apps.fiction.tests.factories import make_fiction
from apps.media import errors
from apps.media import services as media
from apps.users import selectors, services
from apps.users.middleware import PrivacyModeMiddleware
from shared.privacy import PrivacyMode, handle_as_public, nsfw_only, request_mode
from tests.helpers import make_owner_client, unlock

CLOSED = {"detail": "Nhập PIN để mở phần NSFW."}
STATUS = "/api/privacy/status"
SECTION_PATHS = (
    "/api/nsfw/", "/api/nsfw/fiction", "/api/nsfw/health", "/api/nsfw/privacy/status",
    "/api/nsfw/auth/csrf", "/api/nsfw/docs", "/api/nsfw/no-such-page",
)  # fmt: skip
pytestmark = pytest.mark.django_db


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
    return make_owner_client()


def status(client: Client) -> str:
    return str(client.get(STATUS).json()["mode"])


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("privacy_status", []),
        ("media_small", ["01a21afd-4d77-7357-b526-cc329088ca3b"]),
        ("export_module", ["film"]),
    ],
)
def test_every_address_exists_on_both_paths(name: str, args: list[str]) -> None:
    normal, section = reverse(f"api:{name}", args=args), reverse(f"api-nsfw:{name}", args=args)
    assert section == normal.replace("/api/", "/api/nsfw/")
    assert resolve(normal).view_name == f"api:{name}"
    assert resolve(section).view_name == f"api-nsfw:{name}"


@pytest.mark.parametrize("path", SECTION_PATHS)
def test_the_section_answers_401_before_the_login(path: str) -> None:
    normal = Client().get("/api/fiction")
    for response in (Client().get(path), Client().post(path)):
        assert (response.status_code, response.json()) == (401, normal.json())
    assert normal.status_code == 401


@pytest.mark.parametrize("path", SECTION_PATHS)
def test_the_closed_section_answers_one_403(path: str, owner: Client) -> None:
    for response in (owner.get(path), owner.post(path), owner.delete(path)):
        assert (response.status_code, response.json()) == (403, CLOSED)
        assert "no-store" in response["Cache-Control"]


def test_no_view_runs_while_the_section_is_closed(owner: Client) -> None:
    response = owner.post(
        "/api/nsfw/platforms", {"name": "Synthetic"}, content_type="application/json"
    )
    assert response.status_code == 403
    assert "Synthetic" not in owner.get("/api/platforms").content.decode()


def test_the_open_section_answers_404_for_an_unknown_path(owner: Client) -> None:
    unlock(owner)
    assert owner.get("/api/nsfw/no-such-page").status_code == 404
    assert owner.get("/api/nsfw/fiction").status_code == 200


def test_the_section_closes_after_ten_minutes(owner: Client, clock: FakeClock) -> None:
    unlock(owner)
    clock.current += selectors.IDLE_TIMEOUT
    assert owner.get("/api/nsfw/fiction").status_code == 403


def _decided(path: str, *, pin: bool) -> tuple[PrivacyMode, bool]:
    """What the middleware tells the view of this path."""
    seen: list[tuple[PrivacyMode, bool]] = []

    def view(request: HttpRequest) -> HttpResponse:
        seen.append((request_mode(request), nsfw_only(request)))
        return HttpResponse()

    client = make_owner_client()
    request = RequestFactory().get(path)
    account = selectors.get_account()
    assert account is not None
    request.user = account
    request.session = client.session
    if pin:
        now = services.clock.now().isoformat()
        request.session.update({
            selectors.UNLOCKED_AT_KEY: now, selectors.LAST_ACTION_KEY: now,
            selectors.PROCESS_KEY: selectors.PROCESS_ID,
        })  # fmt: skip
    PrivacyModeMiddleware(view)(request)
    [decided] = seen
    return decided


@pytest.mark.parametrize(
    ("path", "with_pin"),
    [
        ("/api/nsfw/fiction", (PrivacyMode.PRIVATE, True)),
        ("/api/fiction", (PrivacyMode.PUBLIC, False)),
        ("/api/nsfw", (PrivacyMode.PUBLIC, False)),  # no slash: not under the section
        ("/api/nsfwx/fiction", (PrivacyMode.PUBLIC, False)),
        ("/admin/", (PrivacyMode.PRIVATE, False)),
        ("/privacy/pin/", (PrivacyMode.PRIVATE, False)),
    ],
)
def test_the_path_decides_what_a_view_sees(path: str, with_pin: tuple[PrivacyMode, bool]) -> None:
    assert _decided(path, pin=True) == with_pin


@pytest.mark.parametrize("path", ["/api/fiction", "/admin/", "/privacy/pin/"])
def test_without_the_pin_every_other_path_is_public(path: str) -> None:
    assert _decided(path, pin=False) == (PrivacyMode.PUBLIC, False)


def test_a_request_nobody_decided_about_is_not_the_section() -> None:
    request = RequestFactory().get("/api/nsfw/fiction")
    assert (request_mode(request), nsfw_only(request)) == (PrivacyMode.PUBLIC, False)
    handle_as_public(request)
    assert nsfw_only(request) is False


def test_the_normal_path_is_the_same_with_the_pin_open(owner: Client) -> None:
    make_fiction("Truyện thường")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    paths = ("/api/fiction", "/api/entries", "/api/tags", f"/api/fiction/{hidden.pk}")
    closed = [owner.get(path) for path in paths]
    unlock(owner)
    opened = [owner.get(path) for path in paths]
    assert [(r.status_code, r.content) for r in opened] == [
        (r.status_code, r.content) for r in closed
    ]
    assert closed[0].json()["count"] == 1
    assert closed[-1].status_code == 404


def test_status_unlock_and_lock_speak_of_the_session(owner: Client) -> None:
    assert status(owner) == "PUBLIC"
    pin = json.dumps({"pin": "271828"})
    assert (
        owner.post("/api/privacy/unlock", pin, content_type="application/json").status_code == 204
    )
    assert status(owner) == "PRIVATE"
    assert owner.get("/api/nsfw/privacy/status").json() == {"mode": "PRIVATE"}
    assert owner.post("/api/nsfw/privacy/lock").status_code == 204
    assert status(owner) == "PUBLIC"
    assert owner.get("/api/nsfw/privacy/status").status_code == 403


@pytest.mark.parametrize("path", ["/api/fiction", "/api/nsfw/fiction"])
def test_a_user_action_on_either_path_extends_an_open_pin(
    path: str, owner: Client, clock: FakeClock
) -> None:
    unlock(owner)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    assert owner.get(path).status_code == 200
    clock.current += timedelta(minutes=2)
    assert status(owner) == "PRIVATE"


@pytest.mark.parametrize(
    "path",
    [
        "/api/privacy/status",
        "/api/nsfw/privacy/status",
        "/api/media/01a21afd-4d77-7357-b526-cc329088ca3b/small",
        "/api/nsfw/media/01a21afd-4d77-7357-b526-cc329088ca3b/small",
        "/api/media/check",
        "/api/nsfw/media/check",
        "/api/nsfw/no-such-page",
    ],
)
def test_passive_paths_do_not_extend_an_open_pin(
    path: str, owner: Client, clock: FakeClock
) -> None:
    unlock(owner)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    owner.get(path)
    clock.current += timedelta(minutes=2)
    assert status(owner) == "PUBLIC"


def test_starting_the_check_of_pictures_is_a_click(owner: Client, clock: FakeClock) -> None:
    """The same address is asked for its state by the page and started by the owner."""
    unlock(owner)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    owner.post("/api/nsfw/media/check")
    clock.current += timedelta(minutes=2)
    assert status(owner) == "PRIVATE"


def test_the_passive_header_counts_in_the_section_too(owner: Client, clock: FakeClock) -> None:
    unlock(owner)
    clock.current += selectors.IDLE_TIMEOUT - timedelta(minutes=1)
    owner.get("/api/nsfw/fiction", headers={"X-PV-Passive": "1"})
    clock.current += timedelta(minutes=2)
    assert status(owner) == "PUBLIC"


def test_an_oversized_upload_is_refused_alike_on_both_paths(owner: Client) -> None:
    too_big = str(media.MAX_UPLOAD_SIZE + 1)
    assert owner.post("/api/nsfw/media", {}, CONTENT_LENGTH=too_big).json() == CLOSED
    unlock(owner)
    for path in ("/api/media", "/api/nsfw/media"):
        refused = owner.post(path, {}, CONTENT_LENGTH=too_big)
        assert refused.status_code == 400
        assert refused.json() == {"detail": errors.UploadTooLarge.public_message}
