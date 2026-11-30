"""Reading what the owner pastes into the quick check (docs/modules/people.md → Slice 4).

Pure functions: no models, no mode. A pasted text is a link, an @handle, a bare token
(a handle or a platform id) or a name.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit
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


@dataclass(frozen=True)
class Reading:
    """Every way the pasted text could name an account; None where it cannot."""

    link: str | None  # cleaned, for comparing with stored links
    url: str | None  # as pasted, for the "Thêm" form
    handle: str | None
    external_id: str | None
    name: str | None
    platform_id: UUID | None  # guessed from the link's domain


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    for prefix in HOST_PREFIXES:
        host = host.removeprefix(prefix)
    return host


def clean_link(url: str) -> str:
    """A link without scheme, `www.`/`m.`, query, fragment or trailing slash, lower case,
    so two forms of the same profile link compare equal."""
    parts = urlsplit(url.strip())
    return f"{_host(url.strip())}{parts.path.rstrip('/')}".lower()


def _platform_for(host: str) -> UUID | None:
    for platform_id, domains in PLATFORM_DOMAINS.items():
        if any(host == domain or host.endswith(f".{domain}") for domain in domains):
            return platform_id
    return None


def _handle_from_path(path: str) -> str | None:
    parts = [part for part in path.split("/") if part]
    marked = [part for part in parts if part.startswith("@")]
    chosen = marked[0] if marked else (parts[0] if parts else None)
    return chosen.lstrip("@") or None if chosen else None


def read(text: str) -> Reading:
    cleaned = unicodedata.normalize("NFC", text).strip()
    if cleaned.lower().startswith(URL_SCHEMES):
        return Reading(
            link=clean_link(cleaned),
            url=cleaned,
            handle=_handle_from_path(urlsplit(cleaned).path),
            external_id=None,
            name=None,
            platform_id=_platform_for(_host(cleaned)),
        )
    token = cleaned.lstrip("@").strip()
    one_word = bool(token) and not any(char.isspace() for char in token)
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
