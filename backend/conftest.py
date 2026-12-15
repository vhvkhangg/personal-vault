import pytest

from apps.feed import adapters


@pytest.fixture(autouse=True)
def _disable_real_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    class OfflineFetcher:
        def fetch(self, url: str, *, etag: str, last_modified: str) -> adapters.FetchAnswer:
            raise AssertionError("Feed tests need a fake fetcher")

    monkeypatch.setattr(adapters, "feed_fetcher", OfflineFetcher)
