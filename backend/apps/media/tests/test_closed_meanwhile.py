"""The PIN ends while a picture opens, which may take a minute on a busy machine (docs/privacy.md):
nothing of an NSFW picture, or of a page that names its entry, is sent then."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.media import errors, services
from apps.media.models import Media
from apps.media.services import keys as image_keys
from apps.media.tests.factories import T0, picture_bytes, private_picture, upload
from apps.sync import adapters as sync_adapters
from apps.sync.tests.fakes import FakeCipher
from apps.users import services as users
from apps.users.tests.test_privacy_http import FakeClock
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
PRIVATE = PrivacyMode.PRIVATE
CLOSED = {"detail": "Nhập PIN để mở phần NSFW."}
LIST = "/admin/media/media/"


class SlowCipher(FakeCipher):
    """Something happens while it opens a file."""

    def __init__(self) -> None:
        self.meanwhile: Callable[[], object] | None = None

    def decrypt(self, data: bytes, secret: str) -> bytes:
        if self.meanwhile is not None:
            happens, self.meanwhile = self.meanwhile, None
            happens()
        return super().decrypt(data, secret)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock(users.clock.now())
    monkeypatch.setattr(users, "clock", fake)
    return fake


@pytest.fixture
def owner(clock: FakeClock) -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.fixture
def slow(drive: Path, monkeypatch: pytest.MonkeyPatch) -> SlowCipher:
    cipher = SlowCipher()
    monkeypatch.setattr(sync_adapters, "cipher", cipher)
    monkeypatch.setattr(image_keys, "_identities", {})
    monkeypatch.setattr(image_keys, "_retry_key_after", {})
    return cipher


def _picture(data: bytes, *, nsfw: bool) -> Media:
    name = "Synthetic CANARY-PRIVATE story" if nsfw else "Synthetic story"
    [row] = services.add_media(
        make_fiction(name, nsfw=nsfw).pk, mode=PRIVATE, files=[upload(data=data)], now=T0
    )
    image_keys._identities.clear()  # the app started again: the key is opened anew
    return row


def _locked_in_another_tab(owner: Client, clock: FakeClock) -> None:
    other = Client()
    other.cookies["sessionid"] = str(owner.session.session_key)
    assert other.post("/privacy/lock/").status_code == 302


def _ten_minutes_pass(owner: Client, clock: FakeClock) -> None:
    clock.current += timedelta(minutes=10, seconds=1)


ENDS = pytest.mark.parametrize("end", [_locked_in_another_tab, _ten_minutes_pass])


@ENDS
@pytest.mark.parametrize("file", ["file", "small"])
def test_an_nsfw_picture_is_not_sent_once_the_pin_ended(
    owner: Client,
    clock: FakeClock,
    slow: SlowCipher,
    end: Callable[[Client, FakeClock], None],
    file: str,
) -> None:
    row = _picture(private_picture(), nsfw=True)
    slow.meanwhile = lambda: end(owner, clock)

    response = owner.get(f"/api/nsfw/media/{row.pk}/{file}")

    assert slow.meanwhile is None  # it did end while the picture opened
    assert (response.status_code, response.json()) == (403, CLOSED)
    assert "no-store" in response["Cache-Control"]


@ENDS
def test_an_nsfw_picture_that_does_not_open_says_nothing_once_the_pin_ended(
    owner: Client,
    clock: FakeClock,
    slow: SlowCipher,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[Client, FakeClock], None],
) -> None:
    """That there is such a picture is not told either."""
    row = _picture(private_picture(), nsfw=True)

    def ends_then_fails() -> None:
        end(owner, clock)
        raise errors.MediaCannotOpen

    slow.meanwhile = ends_then_fails
    response = owner.get(f"/api/nsfw/media/{row.pk}/file")
    assert slow.meanwhile is None
    assert (response.status_code, response.json()) == (403, CLOSED)


@pytest.mark.parametrize("file", ["file", "small"])
def test_an_nsfw_picture_is_sent_while_the_pin_holds(
    owner: Client, clock: FakeClock, slow: SlowCipher, file: str
) -> None:
    row = _picture(private_picture(), nsfw=True)

    def a_minute_passes() -> None:
        clock.current += timedelta(minutes=1)

    slow.meanwhile = a_minute_passes
    response = owner.get(f"/api/nsfw/media/{row.pk}/{file}")
    assert slow.meanwhile is None
    assert response.status_code == 200
    assert file == "small" or response.content == private_picture()


# Not here: the original while the lock is pressed. That request counts as an action of the owner,
# so Django saves its session at the end, finds it gone and answers 400, as for any slow request.
@pytest.mark.parametrize(
    ("file", "end"),
    [
        ("file", _ten_minutes_pass),
        ("small", _ten_minutes_pass),
        ("small", _locked_in_another_tab),
    ],
)
def test_an_ordinary_picture_is_sent_whatever_happens_to_the_pin(
    owner: Client,
    clock: FakeClock,
    slow: SlowCipher,
    end: Callable[[Client, FakeClock], None],
    file: str,
) -> None:
    row = _picture(picture_bytes(), nsfw=False)
    slow.meanwhile = lambda: end(owner, clock)
    response = owner.get(f"/api/media/{row.pk}/{file}")
    assert slow.meanwhile is None
    assert response.status_code == 200
    assert file == "small" or response.content == picture_bytes()


def test_the_list_of_pictures_is_not_sent_once_the_lock_is_pressed(
    owner: Client, clock: FakeClock, slow: SlowCipher
) -> None:
    """It needs no check of its own: opening it is an action of the owner, so its 10 minutes start
    anew, and the lock removes the session that Django would save, so nothing of it is sent."""
    _picture(private_picture(), nsfw=True)
    assert "CANARY-PRIVATE" in owner.get(LIST).content.decode()
    image_keys._identities.clear()
    slow.meanwhile = lambda: _locked_in_another_tab(owner, clock)

    response = owner.get(LIST)

    assert slow.meanwhile is None
    assert response.status_code == 400
    assert "CANARY-PRIVATE" not in response.content.decode()
