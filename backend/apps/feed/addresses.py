"""Which web addresses the module takes: any page for an article, only public ones for a picture.

Its own module because both `parsing` and `adapters`, which do not import each other, need it."""

import re
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import urlsplit

from apps.feed.models import URL_MAX
from shared.text import clean_multiline

# IPv6 ranges whose last 32 bits are the IPv4 address really meant.
_HOLD_IPV4 = tuple(ip_network(text) for text in ("::/96", "::ffff:0:0/96", "64:ff9b::/96"))
_LOCAL_NAMES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_DOTTED_NAME = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)+")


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


def public_image_url(text: object) -> str:
    """The address of a picture, or "" when it is none or may lead to this computer or the local
    network: the browser and the app ask for it by themselves, whatever a feed wrote there."""
    url = clean_url(text)
    if not url:
        return ""
    parts = urlsplit(url)
    if "@" in parts.netloc or not _is_public_host(parts.hostname or ""):
        return ""
    return url


def is_public_ip(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address):
        if address.is_site_local:
            return False
        if any(address in network for network in _HOLD_IPV4):
            address = IPv4Address(int(address) & 0xFFFF_FFFF)
    return address.is_global and not address.is_multicast


def _is_public_host(host: str) -> bool:
    """Only a host in plain ASCII: elsewhere browsers skip or change characters, by tables that
    grow with Unicode, so `127.0.0.1` can be hidden there. A real name of another script comes as
    `xn--…`; one that ends with `-` holds no such letter and is plain text in disguise."""
    if not host.isascii():
        return False
    name = host.lower().removesuffix(".")
    if any(label.startswith("xn--") and label.endswith("-") for label in name.split(".")):
        return False
    try:
        return is_public_ip(ip_address(name))
    except ValueError:
        pass  # a name, or a number only browsers read as an address
    last = name.rpartition(".")[2]
    if last.isdigit() or last.startswith("0x"):
        return False
    return bool(_DOTTED_NAME.fullmatch(name)) and not f".{name}".endswith(_LOCAL_NAMES)
