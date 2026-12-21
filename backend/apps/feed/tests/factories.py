from dataclasses import dataclass, field
from datetime import UTC, datetime
from xml.sax.saxutils import escape

from apps.feed import services
from apps.feed.adapters import FetchAnswer, FetchFailed
from apps.feed.models import Article, Source
from apps.vault.models import NameLanguage
from apps.vault.services import NewName
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 12, 15, 2, 30, tzinfo=UTC)
FEED_URL = "https://example.test/feed"
ARTICLE_URL = "https://www.example.test/post"


def rss(*items: str) -> bytes:
    return (
        '<rss version="2.0"><channel><title>Synthetic feed</title>'
        + "".join(items)
        + "</channel></rss>"
    ).encode()


def rss_item(
    key: str, *, title: str = "Bài thử", url: str = ARTICLE_URL, summary: str = "Tóm tắt thử"
) -> str:
    return (
        f'<item><guid isPermaLink="false">{escape(key)}</guid>'
        f"<title>{escape(title)}</title><link>{escape(url)}</link>"
        f"<description>{escape(summary)}</description></item>"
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


def source(
    *, url: str = FEED_URL, name: str = "Nguồn thử", nsfw: bool = False,
    override: Sensitivity | None = None, now: datetime = T0,
) -> Source:  # fmt: skip
    return services.create_source(
        mode=PrivacyMode.PRIVATE, now=now, names=[NewName(name, NameLanguage.VI)],
        url=url, nsfw=nsfw, sensitivity_override=override,
    )  # fmt: skip


def article(
    *, url: str = ARTICLE_URL, name: str = "Bài đã giữ", summary: str = "",
    override: Sensitivity | None = None, now: datetime = T0,
) -> Article:  # fmt: skip
    return services.create_article(
        mode=PrivacyMode.PRIVATE, now=now, names=[NewName(name, NameLanguage.VI)],
        url=url, summary=summary, published_at=None, sensitivity_override=override,
    )  # fmt: skip
