from dataclasses import dataclass, field
from datetime import UTC, datetime
from xml.sax.saxutils import escape, quoteattr

from apps.feed import services
from apps.feed.adapters import FetchAnswer, FetchFailed
from apps.feed.models import Article, Source
from apps.vault.models import NameLanguage
from apps.vault.services import NewName
from apps.vault.tests.factories import force_nsfw
from shared.privacy import PrivacyMode

T0 = datetime(2026, 12, 15, 2, 30, tzinfo=UTC)
FEED_URL = "https://example.test/feed"
ARTICLE_URL = "https://www.example.test/post"


def rss(*items: str) -> bytes:
    return (
        '<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"'
        ' xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        "<channel><title>Synthetic feed</title>" + "".join(items) + "</channel></rss>"
    ).encode()


def rss_item(
    key: str, *, title: str = "Bài thử", url: str = ARTICLE_URL, summary: str = "Tóm tắt thử",
    picture: str = "",
) -> str:  # fmt: skip
    thumbnail = f"<media:thumbnail url={quoteattr(picture)}/>" if picture else ""
    return (
        f'<item><guid isPermaLink="false">{escape(key)}</guid>'
        f"<title>{escape(title)}</title><link>{escape(url)}</link>"
        f"<description>{escape(summary)}</description>{thumbnail}</item>"
    )


class OfflineFetcher:
    def fetch(self, url: str, *, etag: str, last_modified: str) -> FetchAnswer:
        raise AssertionError("Feed tests need a fake fetcher")


@dataclass
class FakeFetcher:
    answers: dict[str, FetchAnswer | FetchFailed] = field(default_factory=dict)
    calls: list[tuple[str, str, str]] = field(default_factory=list)

    def fetch(self, url: str, *, etag: str, last_modified: str) -> FetchAnswer:
        self.calls.append((url, etag, last_modified))
        answer = self.answers[url]
        if isinstance(answer, FetchFailed):
            raise answer
        return answer


class OfflinePictures:
    def fetch(self, url: str) -> bytes:
        raise AssertionError("Feed tests need a fake picture fetcher")


@dataclass
class FakePictures:
    answers: dict[str, bytes | Exception] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def fetch(self, url: str) -> bytes:
        self.calls.append(url)
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return answer


def source(
    *, url: str = FEED_URL, name: str = "Nguồn thử", nsfw: bool = False, now: datetime = T0
) -> Source:
    """`nsfw` forces the mark on the row: no service gives it to a feed entry."""
    row = services.create_source(
        mode=PrivacyMode.PUBLIC, now=now, names=[NewName(name, NameLanguage.VI)], url=url
    )
    if nsfw:
        force_nsfw(row)
    return row


def article(
    *, url: str = ARTICLE_URL, name: str = "Bài đã giữ", summary: str = "", nsfw: bool = False,
    now: datetime = T0,
) -> Article:  # fmt: skip
    row = services.create_article(
        mode=PrivacyMode.PUBLIC, now=now, names=[NewName(name, NameLanguage.VI)],
        url=url, summary=summary, published_at=None,
    )  # fmt: skip
    if nsfw:
        force_nsfw(row)
    return row
