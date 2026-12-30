"""Turn the downloaded bytes into plain item values without reading any source."""

import re
from calendar import timegm
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlsplit

import feedparser  # type: ignore[import-untyped]
from django.utils import timezone

from apps.feed.addresses import clean_url, public_image_url
from apps.feed.models import FIRST_YEAR, KEY_MAX, LAST_YEAR, SUMMARY_MAX, TITLE_MAX
from shared.text import clean_multiline, html_to_text

UNTITLED = "(Không có tiêu đề)"
HTML_SEARCHED = 200_000  # characters of one article looked through for a picture
SMALLEST_SIDE = 50  # pixels: below it an image is a counter or an icon
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# What WordPress puts in a feed beside the picture, without a size: the face of the author and
# emoji (site, start of the path), and its own smileys (class of the `<img>`).
_NOT_THE_PICTURE = (("gravatar.com", "/avatar/"), ("s.w.org", "/images/core/emoji/"))
_SMILEY_CLASS = "wp-smiley"
_PIXELS = re.compile(r"\s*(\d{1,9})(\.\d*)?\s*(px)?\s*", re.IGNORECASE)  # not "100%"


@dataclass(frozen=True)
class ParsedItem:
    key: str
    url: str
    title: str
    summary: str
    image_url: str
    published_at: datetime | None
    sort_at: datetime


@dataclass(frozen=True)
class ParsedFeed:
    items: tuple[ParsedItem, ...]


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


class _Images(HTMLParser):
    """The `src` of every `<img>` that is no smiley and not said to be small."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        src = values.get("src")
        if tag != "img" or not src or _SMILEY_CLASS in (values.get("class") or "").split():
            return
        if not any(_is_small(values.get(side)) for side in ("width", "height")):
            self.found.append(src)


def _is_small(size: str | None) -> bool:
    pixels = _PIXELS.fullmatch(size or "")
    return pixels is not None and int(pixels[1]) < SMALLEST_SIDE


def _images_in_text(entry: Mapping[str, Any]) -> Iterator[str]:
    left = HTML_SEARCHED
    for html in (entry.get("summary"), *(part.get("value") for part in entry.get("content") or ())):
        images = _Images()
        images.feed((html or "")[:left])
        left -= len(html or "")
        yield from images.found
        if left <= 0:
            return


def _picture_addresses(entry: Mapping[str, Any]) -> Iterator[str]:
    """What may be the picture of the article, the surest place first."""
    for thumbnail in entry.get("media_thumbnail") or ():
        yield thumbnail.get("url") or ""
    for content in entry.get("media_content") or ():
        medium, kind = content.get("medium") or "", content.get("type") or ""
        if medium == "image" or _is_image_type(kind) or not (medium or kind):
            yield content.get("url") or ""
    for link in entry.get("links") or ():  # feedparser keeps an enclosure among the links
        if link.get("rel") == "enclosure" and _is_image_type(link.get("type") or ""):
            yield link.get("href") or ""
    yield from _images_in_text(entry)


def _is_image_type(kind: str) -> bool:
    return kind.lower().startswith("image/")


def _image_url(entry: Mapping[str, Any], *, article_url: str) -> str:
    scheme = "http:" if article_url.startswith("http:") else "https:"
    for address in _picture_addresses(entry):
        raw = address.strip()
        url = public_image_url(scheme + raw if raw.startswith("//") else raw)
        if url and not _is_beside_the_picture(url):
            return url
    return ""


def _is_beside_the_picture(url: str) -> bool:
    parts = urlsplit(url)
    return any(
        f".{parts.hostname}".endswith(f".{site}") and parts.path.startswith(start)
        for site, start in _NOT_THE_PICTURE
    )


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
        image_url=_image_url(entry, article_url=url),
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
