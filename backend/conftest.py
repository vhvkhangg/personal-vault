import pytest

from apps.feed import adapters
from apps.feed.tests.factories import OfflineFetcher


@pytest.fixture(autouse=True)
def _disable_real_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "feed_fetcher", OfflineFetcher)
