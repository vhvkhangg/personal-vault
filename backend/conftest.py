import threading
from collections.abc import Iterator

import pytest
from pytest_django.fixtures import Settings

from apps.feed import adapters
from apps.feed.tests.factories import OfflineFetcher
from apps.sync import adapters as sync_adapters
from apps.sync.tests.fakes import FakeDriveFinder, FakeProcessEnd
from config.settings import restore_page


@pytest.fixture(autouse=True)
def _disable_real_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "feed_fetcher", OfflineFetcher)


@pytest.fixture(autouse=True)
def _never_look_for_a_real_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may find, read or write the owner's Google Drive."""
    monkeypatch.setattr(sync_adapters, "drive_finder", FakeDriveFinder())


@pytest.fixture(autouse=True)
def process_end(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeProcessEnd]:
    """No test may end the process that runs it."""
    fake = FakeProcessEnd()
    monkeypatch.setattr(sync_adapters, "process_end", fake)
    yield fake
    for thread in threading.enumerate():
        if thread.name == "pv-leave":  # it lets go of the folder only when it ends
            thread.join(10)


@pytest.fixture
def restore_server(settings: Settings) -> None:
    """The settings of the restore server over those of the tests, as `prod_restore` lays them
    over the real ones."""
    for name, value in vars(restore_page).items():
        if name.isupper():
            setattr(settings, name, value)
