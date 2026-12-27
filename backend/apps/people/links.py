"""Reading what the owner pastes into the quick check (docs/modules/people.md → Slice 4).

Pure functions: no models, no mode, and they never raise: a link Python cannot parse
(a full-width solidus U+FF0F from a share text) reads as plain text and matches no stored link. A
pasted text is a link, an @handle, a bare token (a handle or a platform id) or a name.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import SplitResult, parse_qsl, unquote, urlsplit
from uuid import UUID

URL_SCHEMES = ("http://", "https://")
HOST_PREFIXES = ("www.", "m.")

# The seeded platforms (fixed ids, people migration 0003) by the domains their links
# use. A host matches a domain or ends with "." + it; added platforms are chosen by hand.
PLATFORM_DOMAINS: dict[UUID, tuple[str, ...]] = {
    UUID("01a21afd-4d77-7357-b526-cc311dbdfbc2"): ("douyin.com", "iesdouyin.com"),  # Douyin
    UUID("01a21afd-4d77-7357-b526-cc329088ca3b"): ("tiktok.com",),  # TikTok
    UUID("01a21afd-4d77-7357-b526-cc33e81ba685"): ("facebook.com", "fb.com"),  # Facebook
    UUID("01a21afd-4d77-7357-b526-cc344010ce80"): ("instagram.com",),  # Instagram
    UUID("01a21afd-4d77-7357-b526-cc35fce8fcc5"): ("weibo.com", "weibo.cn"),  # Weibo
    UUID("01a21afd-4d77-7357-b526-cc368632804d"): ("xiaohongshu.com", "xhslink.com"),
    UUID("01a21afd-4d77-7357-b526-cc375a1a5bb4"): ("bilibili.com", "b23.tv"),  # Bilibili
    UUID("01a21afd-4d77-7357-b526-cc3817dc6d7e"): ("youtube.com", "youtu.be"),  # YouTube
    UUID("01a21afd-4d77-7357-b526-cc39e29e637b"): ("x.com", "twitter.com"),  # X
    UUID("01a21afd-4d77-7357-b526-cc3aee72683d"): ("patreon.com",),  # Patreon
    UUID("01a21afd-4d77-7357-b526-cc3b9b7ef493"): ("pixiv.net",),  # Pixiv
    UUID("01a21afd-4d77-7357-b526-cc3c605b0305"): ("fanbox.cc",),  # Pixiv Fanbox
}
# Short links and video links name a post, not an account: no handle from them.
NO_HANDLE_HOSTS = (
    "youtu.be", "b23.tv", "xhslink.com", "v.douyin.com", "vm.tiktok.com", "vt.tiktok.com",
)  # fmt: skip
# Path words share and profile links put before (or instead of) the account part
# (`douyin.com/user/…`, `youtube.com/shorts/…`). A stop list is never complete: the
# prefilled form is shown, so the owner sees and fixes what was read.
NOT_HANDLES = frozenset(
    {"user", "users", "u", "n", "i", "t", "profile", "profile.php", "member.php", "people",
     "channel", "c", "space", "watch", "video", "videos", "shorts", "live", "playlist", "posts",
     "post", "status", "p", "reel", "reels", "stories", "share", "explore", "artworks", "en"}
)  # fmt: skip
# (platform domain, normalised path) -> the query key that names the account on that page.
ACCOUNT_QUERY_KEYS: dict[tuple[str, str], str] = {
    ("facebook.com", "/profile.php"): "id",
    ("fb.com", "/profile.php"): "id",
    ("pixiv.net", "/member.php"): "id",
}
# (platform domain, normalised path) -> the query key that names one video/post, kept with its
# case so two videos on `/watch` never match as one account; fills neither handle nor id.
CONTENT_QUERY_KEYS: dict[tuple[str, str], str] = {
    ("youtube.com", "/watch"): "v",
    ("facebook.com", "/watch"): "v",
}


@dataclass(frozen=True)
class Reading:
    """Every way the pasted text could name an account; None where it cannot."""

    link: str | None  # cleaned, for comparing with stored links
    url: str | None  # as pasted, for the "Thêm" form
    handle: str | None
    external_id: str | None
    name: str | None
    platform_id: UUID | None  # guessed from the link's domain


def _split(url: str) -> SplitResult | None:
    try:
        return urlsplit(url.strip())
    except ValueError:  # e.g. a full-width solidus (U+FF0F) in the host after NFKC
        return None


def _host(parts: SplitResult) -> str:
    try:
        host = (parts.hostname or "").lower()
    except ValueError:  # a bracketed host that is not an IP address
        return ""
    for prefix in HOST_PREFIXES:
        host = host.removeprefix(prefix)
    return host


def _host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _query_value(parts: SplitResult, keys: Mapping[tuple[str, str], str]) -> tuple[str, str] | None:
    host = _host(parts)
    path = unquote(parts.path).rstrip("/").lower()
    key = next(
        (
            query_key
            for (domain, expected_path), query_key in keys.items()
            if path == expected_path and _host_matches(host, domain)
        ),
        None,
    )
    if key is None or not parts.query:
        return None
    for query_key, value in parse_qsl(parts.query, keep_blank_values=False):
        cleaned = unicodedata.normalize("NFC", value).strip()
        if query_key.lower() == key and cleaned:
            return key, cleaned
    return None


def _account_query(parts: SplitResult) -> tuple[str, str] | None:
    return _query_value(parts, ACCOUNT_QUERY_KEYS)


def clean_link(url: str) -> str:
    """A link without scheme, `www.`/`m.`, fragment or trailing slash, decoded and lower
    case, keeping only the account-naming query key (lower case) or the content key (case as
    pasted) where a platform uses one. "" when the link cannot be read (it then matches nothing)."""
    parts = _split(url)
    if parts is None or not _host(parts):
        return ""
    base = f"{_host(parts)}{unquote(parts.path).rstrip('/')}".lower()
    account_query = _account_query(parts)
    if account_query is not None:
        key, value = account_query
        return f"{base}?{key}={value.lower()}"
    content_query = _query_value(parts, CONTENT_QUERY_KEYS)
    if content_query is not None:
        key, value = content_query
        return f"{base}?{key}={value}"
    return base


def is_readable_link(url: str) -> bool:
    """A link the quick check can read (the account services refuse the others)."""
    return url.strip().lower().startswith(URL_SCHEMES) and clean_link(url) != ""


def _platform_for(host: str) -> UUID | None:
    for platform_id, domains in PLATFORM_DOMAINS.items():
        if any(_host_matches(host, domain) for domain in domains):
            return platform_id
    return None


def _handle_from(parts: SplitResult) -> str | None:
    segments = [s for s in unquote(parts.path).split("/") if s]
    marked = [s for s in segments if s.startswith("@")]
    if marked:  # an explicit "@handle" wins, even in a short link
        return marked[0].lstrip("@") or None
    host = _host(parts)
    if any(_host_matches(host, short) for short in NO_HANDLE_HOSTS):
        return None
    first = segments[0] if segments else None
    return None if first is None or first.lower() in NOT_HANDLES else first


def read(text: str) -> Reading:
    cleaned = unicodedata.normalize("NFC", text).strip()
    parts = _split(cleaned) if cleaned.lower().startswith(URL_SCHEMES) else None
    if parts is not None and _host(parts):
        platform_id = _platform_for(_host(parts))
        handle = _handle_from(parts)
        account_query = _account_query(parts)
        external_id: str | None = None
        if platform_id is not None:
            if account_query is not None:
                external_id = account_query[1]
            elif looks_like_id(handle):
                external_id = handle
        return Reading(
            link=clean_link(cleaned),
            url=cleaned,
            handle=handle,
            external_id=external_id,
            name=None,
            platform_id=platform_id,
        )
    token = cleaned.lstrip("@").strip()
    # An unreadable link is no handle or id (it would be the whole link); only a name.
    one_word = (
        bool(token)
        and not any(char.isspace() for char in token)
        and not cleaned.lower().startswith(URL_SCHEMES)
    )
    return Reading(
        link=None,
        url=None,
        handle=token if one_word else None,
        # Platform ids are not always digits: any one-word token may be one ("@" marks a
        # handle).
        external_id=token if one_word and not cleaned.startswith("@") else None,
        name=token or None,
        platform_id=None,
    )


def looks_like_id(value: str | None) -> bool:
    """ASCII digits only: what the "Thêm" form puts in the id field, not the handle."""
    return value is not None and value.isascii() and value.isdigit()
