import pytest

from apps.feed import adapters
from apps.feed.tests.factories import OfflineFetcher
from apps.sync import adapters as sync_adapters
from apps.sync.tests.fakes import FakeDriveFinder


@pytest.fixture(autouse=True)
def _disable_real_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "feed_fetcher", OfflineFetcher)


@pytest.fixture(autouse=True)
def _never_look_for_a_real_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may find, read or write the owner's Google Drive."""
    monkeypatch.setattr(sync_adapters, "drive_finder", FakeDriveFinder())
