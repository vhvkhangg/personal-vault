"""Turn the downloaded bytes into plain item values without reading any source."""

from calendar import timegm
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from html import unescape
from typing import Any
from urllib.parse import unquote, urlsplit

import feedparser  # type: ignore[import-untyped]
from django.utils import timezone

from apps.feed.models import FIRST_YEAR, KEY_MAX, LAST_YEAR, SUMMARY_MAX, TITLE_MAX, URL_MAX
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


TRACKING_PREFIXES: tuple[str, ...] = ("utm_", "mtm_", "itm_")
TRACKING_NAMES: frozenset[str] = frozenset(
    {
        "vn_source",
        "vn_medium",
        "vn_campaign",
        "vn_campain",
        "vn_term",
        "vn_thumb",
        "vn_aid",
        "zarsrc",
        "gidzl",
        "fbclid",
        "gclid",
        "gclsrc",
        "dclid",
        "gbraid",
        "wbraid",
        "_gl",
        "srsltid",
        "msclkid",
        "twclid",
        "yclid",
        "ysclid",
        "mc_cid",
        "mc_eid",
        "_hsenc",
        "_hsmi",
        "mkt_tok",
    }
)


def _is_tracking(part: str) -> bool:
    name = unquote(part.partition("=")[0]).lower()
    return name in TRACKING_NAMES or name.startswith(TRACKING_PREFIXES)


def _strip_section(section: str) -> tuple[str, bool]:
    if not section:
        return section, False
    parts = section.split("&")
    kept = [part for part in parts if not _is_tracking(part)]
    if len(kept) == len(parts):
        return section, False
    return "&".join(kept), True


def strip_tracking(url: str) -> str:
    """Drop known tracking parameters from a URL's query and fragment."""
    base, has_fragment, fragment = url.partition("#")
    head, has_query, query = base.partition("?")
    new_query, query_changed = _strip_section(query)
    new_fragment, fragment_changed = _strip_section(fragment)
    if not query_changed and not fragment_changed:
        return url
    result = head
    if has_query and (new_query or not query_changed):
        result += "?" + new_query
    if has_fragment and (new_fragment or not fragment_changed):
        result += "#" + new_fragment
    return result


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


def is_possible_date(value: datetime) -> bool:
    """Whether an aware moment is within the years of "ngày đăng", as the owner's clock reads it.

    Compared as moments: moving a date of the year 1 or 9999 to another zone overflows."""
    zone = timezone.get_current_timezone()
    first = datetime(FIRST_YEAR, 1, 1, tzinfo=zone)
    return first <= value < datetime(LAST_YEAR + 1, 1, 1, tzinfo=zone)


def _item_date(entry: Mapping[str, Any]) -> datetime | None:
    for field in ("published_parsed", "updated_parsed"):
        stamp = entry.get(field)
        if stamp is not None:
            try:
                date = _EPOCH + timedelta(seconds=timegm(stamp))
            except ValueError, OverflowError:
                continue
            if is_possible_date(date):
                return date
    return None


def _item(entry: Mapping[str, Any], *, now: datetime) -> ParsedItem:
    link = (entry.get("link") or "").strip()
    url = strip_tracking(clean_url(link))
    title = _plain(entry.get("title") or "", entry.get("title_detail") or {})
    summary = _summary(entry)
    key = (entry.get("id") or "").strip() or url or link
    if not key:
        key = sha256(f"{title}\0{summary}".encode()).hexdigest()
    elif len(key) > KEY_MAX:
        key = "sha256:" + sha256(key.encode()).hexdigest()
    published = _item_date(entry)
    return ParsedItem(
        key=key,
        url=url,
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
