"""The PIN ends, or the entry gets the NSFW mark, while a picture opens, since Google Drive can be
slow (docs/privacy.md): nothing of an NSFW picture, or of a page that names its entry, is sent
then."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.media import errors, services
from apps.media.models import Media
from apps.media.tests.factories import T0, drop_copies, picture_bytes, private_picture, upload
from apps.sync import adapters as sync_adapters
from apps.users import services as users
from apps.users.tests.test_privacy_http import FakeClock
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import assert_pin_page, lock_in_another_tab, make_owner_client, unlock

pytestmark = pytest.mark.django_db
PRIVATE = PrivacyMode.PRIVATE
CLOSED = {"detail": "Nhập PIN để mở phần NSFW."}
LIST = "/admin/media/media/"
ADD = f"{LIST}add/"
SECTION = "/api/nsfw/media"


class SlowOpening:
    """Something happens while a file is opened."""

    meanwhile: Callable[[], object] | None = None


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
def slow(drive: Path, monkeypatch: pytest.MonkeyPatch) -> SlowOpening:
    opening, real = SlowOpening(), sync_adapters.unseal

    def unseal(data: bytes, ring: str) -> bytes:
        if opening.meanwhile is not None:
            happens, opening.meanwhile = opening.meanwhile, None
            happens()
        return real(data, ring)

    monkeypatch.setattr(sync_adapters, "unseal", unseal)
    return opening


def _picture(data: bytes, *, nsfw: bool) -> Media:
    name = "Synthetic CANARY-PRIVATE story" if nsfw else "Synthetic story"
    [row] = services.add_media(
        make_fiction(name, nsfw=nsfw).pk, mode=PRIVATE, files=[upload(data=data)], now=T0
    )
    return row


def _locked_in_another_tab(owner: Client, clock: FakeClock) -> None:
    lock_in_another_tab(owner)


def _ten_minutes_pass(owner: Client, clock: FakeClock) -> None:
    clock.current += timedelta(minutes=10, seconds=1)


ENDS = pytest.mark.parametrize("end", [_locked_in_another_tab, _ten_minutes_pass])


@ENDS
@pytest.mark.parametrize("file", ["file", "small"])
def test_an_nsfw_picture_is_not_sent_once_the_pin_ended(
    owner: Client,
    clock: FakeClock,
    slow: SlowOpening,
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
    slow: SlowOpening,
    end: Callable[[Client, FakeClock], None],
) -> None:
    """That there is such a picture is not told either."""
    row = _picture(private_picture(), nsfw=True)
    drop_copies()  # what fails is then the file on Drive, whose answer is the owner's

    def ends_then_fails() -> None:
        end(owner, clock)
        raise errors.MediaCannotOpen

    slow.meanwhile = ends_then_fails
    response = owner.get(f"/api/nsfw/media/{row.pk}/file")
    assert slow.meanwhile is None
    assert (response.status_code, response.json()) == (403, CLOSED)


@pytest.mark.parametrize("file", ["file", "small"])
def test_an_nsfw_picture_is_sent_while_the_pin_holds(
    owner: Client, clock: FakeClock, slow: SlowOpening, file: str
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
    slow: SlowOpening,
    end: Callable[[Client, FakeClock], None],
    file: str,
) -> None:
    row = _picture(picture_bytes(), nsfw=False)
    slow.meanwhile = lambda: end(owner, clock)
    response = owner.get(f"/api/media/{row.pk}/{file}")
    assert slow.meanwhile is None
    assert response.status_code == 200
    assert file == "small" or response.content == picture_bytes()


@pytest.mark.parametrize("is_damaged", [False, True])
@pytest.mark.parametrize("mode", list(PrivacyMode))
def test_a_picture_marked_nsfw_while_it_is_read_is_hidden_without_the_pin(
    slow: SlowOpening, mode: PrivacyMode, is_damaged: bool, drive: Path
) -> None:
    """A sync can bring the mark meanwhile."""
    row = _picture(private_picture(), nsfw=False)
    drop_copies()
    if is_damaged:
        (drive / services.original_path(row)).write_bytes(b"synthetic damage")
    slow.meanwhile = lambda: vault.set_nsfw(row.entry_id, mode=PRIVATE, nsfw=True, now=T0)

    if mode is PRIVATE and not is_damaged:
        assert services.read_picture(row.pk, mode=mode, small=False).data == private_picture()
    else:
        error = errors.MediaCannotOpen if mode is PRIVATE else errors.MediaNotFound
        with pytest.raises(error):
            services.read_picture(row.pk, mode=mode, small=False)
    assert slow.meanwhile is None


@ENDS
def test_the_list_of_pictures_is_not_sent_once_the_pin_ended(
    owner: Client,
    clock: FakeClock,
    slow: SlowOpening,
    end: Callable[[Client, FakeClock], None],
) -> None:
    _picture(private_picture(), nsfw=True)
    assert "CANARY-PRIVATE" in owner.get(LIST).content.decode()
    slow.meanwhile = lambda: end(owner, clock)

    response = owner.get(LIST)

    assert slow.meanwhile is None
    assert_pin_page(response, back_to=LIST)


def test_the_page_that_adds_pictures_is_not_sent_once_the_pin_ended(
    owner: Client, drive: Path, pin_ends: Callable[[Client], None]
) -> None:
    make_fiction("Synthetic CANARY-PRIVATE story", nsfw=True)
    assert "CANARY-PRIVATE" in owner.get(ADD).content.decode()
    pin_ends(owner)
    assert_pin_page(owner.get(ADD), back_to=ADD)


def test_pictures_added_as_the_pin_ended_are_there_once(
    owner: Client, drive: Path, pin_ends: Callable[[Client], None]
) -> None:
    """They were saved, so the PIN page leads on to the list, not back to the form."""
    entry = make_fiction("Synthetic CANARY-PRIVATE story", nsfw=True)
    pin_ends(owner)
    response = owner.post(ADD, {"entry": entry.pk, "pictures": upload(data=private_picture())})
    assert_pin_page(response, back_to=LIST)
    assert Media.objects.count() == 1

    unlock(owner)
    page = owner.get(LIST).content.decode()
    assert "Synthetic CANARY-PRIVATE story" in page
    assert "Đã thêm 1 ảnh." not in page  # it went with the answer
    another = upload(data=private_picture(color="blue"))
    response = owner.post(ADD, {"entry": entry.pk, "pictures": another})
    assert response["Location"] == LIST
    assert "Đã thêm 1 ảnh." in owner.get(LIST).content.decode()


def test_the_section_does_not_say_what_it_added_once_the_pin_ended(
    owner: Client, drive: Path, pin_ends: Callable[[Client], None]
) -> None:
    entry = make_fiction("Synthetic CANARY-PRIVATE story", nsfw=True)
    added = owner.post(SECTION, {"entry": entry.pk, "files": upload(data=private_picture())})
    assert (added.status_code, len(added.json())) == (201, 1)

    pin_ends(owner)
    another = upload(data=private_picture(color="blue"))
    response = owner.post(SECTION, {"entry": entry.pk, "files": another})
    assert (response.status_code, response.json()) == (403, CLOSED)
    assert "no-store" in response["Cache-Control"]
    assert Media.objects.count() == 2  # what was written stays
