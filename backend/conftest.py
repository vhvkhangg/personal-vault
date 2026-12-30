import threading
from collections.abc import Callable, Iterator
from datetime import datetime

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.feed import adapters
from apps.feed.tests.factories import OfflineFetcher, OfflinePictures
from apps.finance import adapters as finance_adapters
from apps.finance.tests.gmail_fakes import FakeGmailKeys, OfflineGoogleSignIn, offline_mail_box
from apps.sync import adapters as sync_adapters
from apps.sync.tests.fakes import FakeDriveFinder, FakeProcessEnd
from apps.users import services as user_services
from apps.users.selectors import IDLE_TIMEOUT
from config.settings import restore_page
from tests.helpers import lock_in_another_tab, while_answering


@pytest.fixture(autouse=True)
def _disable_real_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "feed_fetcher", OfflineFetcher)
    monkeypatch.setattr(adapters, "picture_fetcher", OfflinePictures)


@pytest.fixture(autouse=True)
def _disable_real_gmail(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test may touch Windows Credential Manager for Gmail or talk to Google."""
    from apps.finance.services import mail_box as mail_box_service

    keys = FakeGmailKeys()
    monkeypatch.setattr(finance_adapters, "gmail_keys", lambda: keys)
    monkeypatch.setattr(finance_adapters, "google_sign_in", OfflineGoogleSignIn)
    monkeypatch.setattr(finance_adapters, "mail_box", offline_mail_box)
    mail_box_service._clear_sign_in_attempt()
    yield
    mail_box_service._clear_sign_in_attempt()


@pytest.fixture(autouse=True)
def _never_look_for_a_real_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may find, read or write the owner's Google Drive."""
    monkeypatch.setattr(sync_adapters, "drive_finder", FakeDriveFinder())


@pytest.fixture(autouse=True)
def _disk_has_room(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets a disk with room, whatever the computer has."""
    monkeypatch.setattr(
        sync_adapters, "free_disk_bytes", lambda _path: 10 * sync_adapters.MIN_FREE_DISK
    )


@pytest.fixture(autouse=True)
def process_end(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProcessEnd]:
    """No test may end the process that runs it."""
    fake = FakeProcessEnd()
    monkeypatch.setattr(sync_adapters, "process_end", fake)
    yield fake
    for thread in threading.enumerate():
        if thread.name == "pv-leave":  # it lets go of the folder only when it ends
            thread.join(10)


@pytest.fixture(params=["the lock in another tab", "ten minutes"])
def pin_ends(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Client], None]:
    """Call it with a client whose PIN is open: the PIN ends while its next request is answered."""

    class Clock:
        current = user_services.clock.now()

        def now(self) -> datetime:
            return self.current

    clock = Clock()
    monkeypatch.setattr(user_services, "clock", clock)

    def ten_minutes_pass() -> None:
        clock.current += IDLE_TIMEOUT

    def arrange(client: Client) -> None:
        if request.param == "ten minutes":
            while_answering(client, ten_minutes_pass)
        else:
            while_answering(client, lambda: lock_in_another_tab(client))

    return arrange


@pytest.fixture
def restore_server(settings: Settings) -> None:
    """The settings of the restore server over those of the tests, as `prod_restore` lays them
    over the real ones."""
    for name, value in vars(restore_page).items():
        if name.isupper():
            setattr(settings, name, value)
