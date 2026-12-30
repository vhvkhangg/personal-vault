"""Which picture addresses the app shows and loads (docs/modules/small-gaps.md → 5. Feeds)."""

from ipaddress import ip_address

import pytest

from apps.feed.addresses import is_public_ip, public_image_url


@pytest.mark.parametrize(
    "url",
    [
        "https://img.example.test/a.jpg",
        "http://img.example.test:8080/a.jpg",
        "https://img.example.test/ảnh/é.jpg?w=100&h=50",
        "https://img.example.test./a.jpg",
        "http://example.com./",
        "https://xn--bo-lna.example.test/a.jpg",
        "https://IMG.Example.Test/a.jpg",
        "https://localhost.example.test/a.jpg",
        "https://1.example.test/a.jpg",
        "https://my_cdn.example.test/a.jpg",
        "http://8.8.8.8/a.jpg",
        "http://[2606:4700:4700::1111]/a.jpg",
        "http://[2606:4700:4700::1111]:8080/a.jpg",
    ],
)
def test_a_public_address_is_kept_as_it_is(url: str) -> None:
    assert public_image_url(f" {url}\n") == url


@pytest.mark.parametrize(
    "url",
    [
        # not an address of a page
        "",
        None,
        "a.jpg",
        "/a.jpg",
        "//img.example.test/a.jpg",
        "ftp://img.example.test/a.jpg",
        "file:///C:/a.jpg",
        "data:image/png;base64,AAAA",
        "javascript:alert(1)",
        "https://img.example.test/a b.jpg",
        "https://img.example.test:port/a.jpg",
        # a user name
        "https://user@img.example.test/a.jpg",
        "https://user:secret@img.example.test/a.jpg",
        "https://@img.example.test/a.jpg",
        # this computer and the local network by number
        "http://127.0.0.1/a.jpg",
        "http://127.0.0.1./a.jpg",
        "http://127.0.0.1:8765/a.jpg",
        "http://0.0.0.0/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.1.1/",
        "http://100.64.0.1/",
        "http://224.0.0.1/",
        "http://255.255.255.255/",
        "http://[::1]/",
        "http://[::]/",
        "http://[fe80::1]/",
        "http://[fe80::1%25eth0]/",
        "http://[fc00::1]/",
        "http://[fec0::1]/",
        "http://[ff02::1]/",
        "http://[::ffff:10.0.0.1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::127.0.0.1]/",
        "http://[64:ff9b::10.0.0.1]/",
        # numbers browsers read as an IPv4 address
        "http://2130706433/",
        "http://127.1/",
        "http://127.0.1/",
        "http://0x7f.1/",
        "http://0x7f000001/",
        "http://127.0.0.0x1/",
        "http://0177.0.0.1/",
        "http://127.0.0.1.1/",
        "http://127%2e0%2e0%2e1/",
        "http://127。0。0。1/",
        "http://\uff11\uff12\uff17.0.0.1/",  # wide digits
        "http://127.0.0.1\u2064/",
        "http://127.0.0.\U0001fbf1/",
        # a host not in plain ASCII: browsers drop or change many characters there
        "https://báo.example.test/a.jpg",
        "http://127.0.0.1\u180f/x",
        "http://nas.local\u180f/",
        "http://127.0.0.1\u1160/",
        "http://127.0.0.1\u17b4/",
        "http://127.0.0.xn--1-/",
        "http://XN--nas-.local.example.test/",
        # what a browser takes for the end of the host
        "http://127.0.0.1\\.example.test/",
        # names of this computer and of the local network
        "http://localhost/",
        "http://LOCALHOST./",
        "http://local\u00adhost/",
        "http://app.localhost/",
        "http://nas/",
        "http://nas./",
        "http://nas.local/",
        "http://nas.local./",
        "http://NAS.LOCAL/",
        "http://db.internal/",
        "http://router.lan/",
        "http://printer.home.arpa/",
        "http://home.arpa/",
        "http://example..test/",
    ],
)
def test_an_address_that_is_not_public_is_dropped(url: object) -> None:
    assert public_image_url(url) == ""


def test_an_address_longer_than_2000_characters_is_dropped() -> None:
    start = "https://img.example.test/"
    assert public_image_url(start + "a" * (2_000 - len(start)))
    assert public_image_url(start + "a" * (2_001 - len(start))) == ""


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("8.8.8.8", True),
        ("2606:4700:4700::1111", True),
        ("64:ff9b::8.8.8.8", True),  # a public one on a network that has only IPv6
        ("::ffff:8.8.8.8", True),
        ("127.0.0.1", False),
        ("::ffff:192.168.1.1", False),
        ("::192.168.1.1", False),
        ("64:ff9b::192.168.1.1", False),
        ("2002:7f00:1::", False),
        ("fe80::1%5", False),
    ],
)
def test_an_ip_address_is_public_also_by_the_ipv4_inside_it(address: str, public: bool) -> None:
    assert is_public_ip(ip_address(address)) is public
