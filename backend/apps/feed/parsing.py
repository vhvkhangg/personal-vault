"""Turn the downloaded bytes into plain item values without reading any source."""

from calendar import timegm
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from html import unescape
from typing import Any
from urllib.parse import urlsplit

import feedparser  # type: ignore[import-untyped]

from apps.feed.models import KEY_MAX, SUMMARY_MAX, TITLE_MAX, URL_MAX
from shared.text import clean_multiline, html_to_text

UNTITLED = "(Không có tiêu đề)"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class ParsedItem:
    key: str
    url: str
    title: str
    summary: str
    published_at: datetime | None
    sort_at: datetime


@dataclass(frozen=True)
class ParsedFeed:
    items: tuple[ParsedItem, ...]


def clean_url(text: object) -> str:
    """Return a trimmed HTTP(S) URL, or an empty string for an invalid link."""
    if not isinstance(text, str):
        return ""
    url = clean_multiline(text)
    if len(url) > URL_MAX or any(char.isspace() or ord(char) < 32 for char in url):
        return ""
    try:
        parts = urlsplit(url)
        _ = parts.port  # urlsplit defers port validation until it is read.
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return ""
    except ValueError:
        return ""
    return url


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _plain(text: str, detail: Mapping[str, object]) -> str:
    if detail.get("type") == "text/plain":
        return " ".join(clean_multiline(unescape(text)).split())
    return html_to_text(text)


def _summary(entry: Mapping[str, Any]) -> str:
    text = entry.get("summary")
    detail = entry.get("summary_detail")
    if text and detail:
        return _plain(text, detail)
    content = entry.get("content") or []
    return _plain(content[0].get("value") or "", content[0]) if content else _plain(text or "", {})


def _item_date(entry: Mapping[str, Any]) -> datetime | None:
    for field in ("published_parsed", "updated_parsed"):
        stamp = entry.get(field)
        if stamp is not None:
            try:
                return _EPOCH + timedelta(seconds=timegm(stamp))
            except ValueError, OverflowError:
                continue
    return None


def _item(entry: Mapping[str, Any], *, now: datetime) -> ParsedItem:
    link = (entry.get("link") or "").strip()
    title = _plain(entry.get("title") or "", entry.get("title_detail") or {})
    summary = _summary(entry)
    key = (entry.get("id") or "").strip() or link
    if not key:
        key = sha256(f"{title}\0{summary}".encode()).hexdigest()
    elif len(key) > KEY_MAX:
        key = "sha256:" + sha256(key.encode()).hexdigest()
    published = _item_date(entry)
    return ParsedItem(
        key=key,
        url=clean_url(link),
        title=cut(title, TITLE_MAX) or summary[:80] or UNTITLED,
        summary=cut(summary, SUMMARY_MAX),
        published_at=published,
        sort_at=published or now,
    )


def parse_feed(body: bytes, *, now: datetime) -> ParsedFeed | None:
    # Only pass bytes. feedparser also accepts URLs and file names as strings.
    if not isinstance(body, bytes):
        return None
    feed = feedparser.parse(body)
    if not feed.get("version") and not feed.entries:
        return None
    return ParsedFeed(tuple(_item(dict(entry), now=now) for entry in feed.entries))
