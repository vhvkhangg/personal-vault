"""Loading one picture from a site (docs/plans/gaps-12 → Lưu bài): a real server on this computer,
with only the look-up of names and the last step of the connection faked."""

import socket
import ssl
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import sleep
from typing import Any, ClassVar

import pytest

from apps.feed.adapters import PictureRefused, UrlPictureFetcher
from apps.media import services as media

PUBLIC_IP, OTHER_PUBLIC_IP = "93.184.216.34", "8.8.8.8"
PICTURE = b"\x89PNG synthetic bytes"


class Site(BaseHTTPRequestHandler):
    """Answers each path with what the test put in `pages`."""

    pages: ClassVar[dict[str, Callable[[Any], None]]] = {}
    asked: ClassVar[list[tuple[str, dict[str, str]]]] = []

    def do_GET(self) -> None:
        Site.asked.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
        with suppress(ConnectionError):  # the app may hang up in the middle
            Site.pages[self.path](self)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def answer(body: bytes = PICTURE, *, status: int = 200, **headers: str) -> Callable[[Any], None]:
    def write(site: Site) -> None:
        site.send_response(status)
        for name, value in {"Content_Length": str(len(body)), **headers}.items():
            site.send_header(name.replace("_", "-"), value)
        site.end_headers()
        site.wfile.write(body)

    return write


def redirect(to: str, *, status: int = 302) -> Callable[[Any], None]:
    return answer(b"", status=status, Location=to)


@dataclass
class Net:
    """The names of the test and where each connection went."""

    port: int
    names: dict[str, list[str]] = field(default_factory=dict)
    looked_up: list[str] = field(default_factory=list)
    connected: list[str] = field(default_factory=list)

    def url(self, path: str = "/a.png", *, host: str = "img.example.test") -> str:
        return f"http://{host}:{self.port}{path}"


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Iterator[Net]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    world = Net(server.server_address[1], {"img.example.test": [PUBLIC_IP]})
    Site.pages, Site.asked = {"/a.png": answer()}, []
    really_connect = socket.socket.connect

    def look_up(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        world.looked_up.append(host)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, port))
            for address in world.names[host]
        ]

    def connect(self: socket.socket, address: Any) -> None:
        world.connected.append(address[0])
        really_connect(self, ("127.0.0.1", address[1]))

    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    monkeypatch.setattr(socket.socket, "connect", connect)
    yield world
    server.shutdown()
    server.server_close()
    thread.join()


def test_a_picture_is_loaded_with_only_the_expected_headers(net: Net) -> None:
    Site.pages["/%E1%BA%A3nh.png?w=1"] = answer()
    assert UrlPictureFetcher().fetch(net.url("/ảnh.png?w=1#top")) == PICTURE
    ((path, headers),) = Site.asked
    assert path == "/%E1%BA%A3nh.png?w=1"
    assert headers == {
        "host": f"img.example.test:{net.port}",
        "user-agent": "Mozilla/5.0 (compatible; PersonalVault feed reader)",
        "accept": "image/*",
        "accept-encoding": "identity",
        "connection": "close",
    }


def test_the_proxies_of_this_computer_are_not_used(
    net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    assert UrlPictureFetcher().fetch(net.url()) == PICTURE
    assert net.looked_up == ["img.example.test"]


def test_the_connection_goes_to_the_address_that_was_checked(net: Net) -> None:
    answers = iter([[PUBLIC_IP], ["127.0.0.1"]])  # the name changes right after the look-up

    class Changing(dict[str, list[str]]):
        def __getitem__(self, host: str) -> list[str]:
            return next(answers)

    net.names = Changing()
    assert UrlPictureFetcher().fetch(net.url()) == PICTURE
    assert (net.looked_up, net.connected) == (["img.example.test"], [PUBLIC_IP])


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["192.168.1.1"],
        [PUBLIC_IP, "127.0.0.1"],
        ["10.0.0.1", PUBLIC_IP],
        ["::ffff:127.0.0.1"],
        ["fe80::1%5"],
    ],
)
def test_a_name_with_any_local_address_is_refused_before_connecting(
    net: Net, addresses: list[str]
) -> None:
    net.names["img.example.test"] = addresses
    with pytest.raises(PictureRefused):
        UrlPictureFetcher().fetch(net.url())
    assert (net.connected, Site.asked) == ([], [])


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/a.png", "http://localhost/a.png", "file:///C:/a.png", "ftp://a.test/a", ""],
)
def test_an_address_that_is_not_public_is_not_even_looked_up(net: Net, url: str) -> None:
    with pytest.raises(PictureRefused):
        UrlPictureFetcher().fetch(url)
    assert (net.looked_up, net.connected) == ([], [])


def test_another_address_of_the_name_is_tried_when_the_first_does_not_answer(
    net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    net.names["img.example.test"] = [OTHER_PUBLIC_IP, PUBLIC_IP]
    connect = socket.socket.connect

    def first_is_dead(self: socket.socket, address: Any) -> None:
        if address[0] == OTHER_PUBLIC_IP:
            raise ConnectionRefusedError
        connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", first_is_dead)
    assert UrlPictureFetcher().fetch(net.url()) == PICTURE
    net.names["img.example.test"] = [OTHER_PUBLIC_IP]
    with pytest.raises(ConnectionRefusedError):
        UrlPictureFetcher().fetch(net.url())


def test_an_address_that_never_answers_leaves_time_for_the_next(
    net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    net.names["img.example.test"] = [OTHER_PUBLIC_IP, "1.1.1.1", PUBLIC_IP]
    connect = socket.socket.connect
    given: list[float | None] = []

    class Clock:
        now = 0.0

    def only_the_last_answers(self: socket.socket, address: Any) -> None:
        given.append(self.gettimeout())
        if address[0] != PUBLIC_IP:
            Clock.now += self.gettimeout() or 0
            raise TimeoutError
        connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", only_the_last_answers)
    fetcher = UrlPictureFetcher(clock=lambda: Clock.now)
    assert fetcher.fetch(net.url()) == PICTURE
    assert given == pytest.approx([20 / 3, 20 / 3, 20 / 3])


# --- redirects ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_followed_with_a_look_up_of_its_own(net: Net, status: int) -> None:
    net.names["cdn.example.test"] = [OTHER_PUBLIC_IP]
    target = net.url("/b.png", host="cdn.example.test")
    Site.pages |= {"/a.png": redirect(target, status=status), "/b.png": answer(b"b")}
    assert UrlPictureFetcher().fetch(net.url()) == b"b"
    assert net.looked_up == ["img.example.test", "cdn.example.test"]
    assert net.connected == [PUBLIC_IP, OTHER_PUBLIC_IP]
    assert "referer" not in Site.asked[1][1]


def test_a_redirect_may_be_relative_and_hold_letters_outside_ascii(net: Net) -> None:
    raw = "/ảnh b.png".encode().decode("latin-1")  # as a site sends it: the bytes of UTF-8
    Site.pages |= {"/a.png": redirect(raw), "/%E1%BA%A3nh%20b.png": answer(b"b")}
    assert UrlPictureFetcher().fetch(net.url()) == b"b"


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1:{port}/b.png",
        "http://localhost:{port}/b.png",
        "http://inside.example.test:{port}/b.png",
        "file:///C:/b.png",
        "ftp://img.example.test/b.png",
        "",
    ],
)
def test_a_redirect_to_this_computer_or_another_scheme_is_refused(net: Net, target: str) -> None:
    net.names["inside.example.test"] = ["127.0.0.1"]
    Site.pages |= {"/a.png": redirect(target.format(port=net.port)), "/b.png": answer(b"b")}
    with pytest.raises(PictureRefused):
        UrlPictureFetcher().fetch(net.url())
    assert [path for path, _ in Site.asked] == ["/a.png"]


def test_five_redirects_are_followed_and_a_sixth_is_not(net: Net) -> None:
    Site.pages |= {f"/{n}": redirect(f"/{n + 1}") for n in range(6)}
    Site.pages["/6"] = answer(b"end")
    assert UrlPictureFetcher().fetch(net.url("/1")) == b"end"
    Site.asked.clear()
    with pytest.raises(PictureRefused):
        UrlPictureFetcher().fetch(net.url("/0"))
    assert [path for path, _ in Site.asked] == [f"/{n}" for n in range(6)]


# --- answers that are no picture ---------------------------------------------------------


@pytest.mark.parametrize("status", [204, 206, 304, 403, 404, 500])
def test_a_status_that_is_not_200_is_refused(net: Net, status: int) -> None:
    Site.pages["/a.png"] = answer(b"" if status in (204, 304) else PICTURE, status=status)
    with pytest.raises(PictureRefused):
        UrlPictureFetcher().fetch(net.url())


@pytest.mark.parametrize("says_its_size", [True, False])
def test_a_picture_over_the_limit_of_media_is_refused(
    net: Net, monkeypatch: pytest.MonkeyPatch, says_its_size: bool
) -> None:
    assert media.MAX_FILE_SIZE == 30 * 1024**2
    monkeypatch.setattr(media, "MAX_FILE_SIZE", 200_000)

    def endless(site: Site) -> None:  # no length: only counting what comes can end it
        site.send_response(200)
        site.end_headers()
        while True:
            site.wfile.write(b"a" * 50_000)

    Site.pages["/fits"] = answer(b"a" * 200_000)
    Site.pages["/a.png"] = answer(b"a" * 200_001) if says_its_size else endless
    assert len(UrlPictureFetcher().fetch(net.url("/fits"))) == 200_000
    with pytest.raises(PictureRefused):
        UrlPictureFetcher().fetch(net.url())


def test_a_picture_that_stops_halfway_is_refused(net: Net) -> None:
    Site.pages["/a.png"] = answer(PICTURE, Content_Length=str(len(PICTURE) + 1))
    with pytest.raises(PictureRefused):
        UrlPictureFetcher().fetch(net.url())


@pytest.mark.parametrize("part", ["headers", "body"])
def test_a_slow_drip_ends_after_20_seconds_in_all(net: Net, part: str) -> None:
    class Clock:
        """Every byte sent takes one second."""

        now = 0.0

    ended = Event()

    def drip(site: Site) -> None:
        site.wfile.write(b"HTTP/1.1 200 OK\r\n" + (b"X-A: " if part == "headers" else b"\r\n"))
        for _ in range(500):
            Clock.now += 1
            site.wfile.write(b"a")
            if ended.wait(0.005):
                return

    Site.pages["/a.png"] = drip
    try:
        with pytest.raises(TimeoutError):
            UrlPictureFetcher(clock=lambda: Clock.now).fetch(net.url())
    finally:
        ended.set()
    assert 20 <= Clock.now < 100


def test_the_time_already_used_counts_for_the_next_redirect(net: Net) -> None:
    class Clock:
        now = 0.0

    def slow_redirect(site: Site) -> None:
        Clock.now += 12
        redirect("/a.png")(site)

    Site.pages["/a.png"] = slow_redirect
    with pytest.raises(TimeoutError):
        UrlPictureFetcher(clock=lambda: Clock.now).fetch(net.url())
    assert len(Site.asked) == 2


# --- https -------------------------------------------------------------------------------


def test_https_checks_the_name_of_the_site_and_not_the_address(
    net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    names: list[str | None] = []

    def wrap_socket(self: ssl.SSLContext, sock: Any, *, server_hostname: str | None) -> Any:
        assert self.verify_mode is ssl.CERT_REQUIRED
        assert self.check_hostname
        names.append(server_hostname)
        return sock  # the server of the test speaks plain HTTP

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap_socket)
    url = net.url().replace("http://", "https://")
    assert UrlPictureFetcher().fetch(url) == PICTURE
    assert (names, net.connected) == (["img.example.test"], [PUBLIC_IP])


def test_the_certificates_are_read_once_and_only_for_https(
    net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[ssl.SSLContext] = []
    really_make = ssl.create_default_context

    def make() -> ssl.SSLContext:
        sleep(0.05)  # long enough for the other threads to arrive
        made.append(really_make())
        return made[-1]

    monkeypatch.setattr(ssl, "create_default_context", make)
    fetcher = UrlPictureFetcher()
    assert fetcher.fetch(net.url()) == PICTURE
    assert made == []
    url = net.url().replace("http://", "https://")
    with ThreadPoolExecutor(8) as threads:
        loads = [threads.submit(fetcher.fetch, url) for _ in range(8)]
    assert all(isinstance(load.exception(), ssl.SSLError) for load in loads)
    assert len(made) == 1


def test_https_with_a_site_that_does_not_speak_it_fails(net: Net) -> None:
    with pytest.raises(ssl.SSLError):
        UrlPictureFetcher().fetch(net.url().replace("http://", "https://"))
