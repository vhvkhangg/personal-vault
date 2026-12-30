"""The owner-requested HTTP exchanges: a feed, and the picture of an article being saved."""

import socket
import ssl
import string
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from ipaddress import ip_address
from threading import Lock
from typing import Any, Protocol, cast
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.utils.encoding import iri_to_uri

from apps.feed.addresses import is_public_ip, public_image_url
from apps.feed.models import FetchOutcome
from apps.media import services as media

MAX_FEED_BYTES = 5 * 1024 * 1024
TIMEOUT = 20
USER_AGENT = "Mozilla/5.0 (compatible; PersonalVault feed reader)"
ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"
MAX_REDIRECTS = 5
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_PIECE = 64 * 1024


@dataclass(frozen=True)
class FetchAnswer:
    status: int
    body: bytes = b""
    etag: str = ""
    last_modified: str = ""


class FetchFailed(Exception):
    def __init__(self, outcome: FetchOutcome) -> None:
        self.outcome = outcome
        super().__init__(outcome.value)


class FeedFetcher(Protocol):
    def fetch(self, url: str, *, etag: str, last_modified: str) -> FetchAnswer: ...


class _HttpRedirects(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Request | None:
        # urllib's default also follows FTP redirects.
        if urlsplit(newurl).scheme not in {"http", "https"}:
            raise HTTPError(newurl, code, msg, headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class UrlFeedFetcher:
    def fetch(self, url: str, *, etag: str, last_modified: str) -> FetchAnswer:
        headers = {"User-Agent": USER_AGENT, "Accept": ACCEPT}
        try:
            if urlsplit(url).scheme not in {"http", "https"}:
                raise FetchFailed(FetchOutcome.NETWORK)
            request = Request(  # noqa: S310 - scheme checked
                iri_to_uri(url), headers=headers, method="GET"
            )
            # Validators belong to this URL. urllib drops unredirected headers at each hop.
            if etag:
                request.add_unredirected_header("If-None-Match", etag)
            if last_modified:
                request.add_unredirected_header("If-Modified-Since", last_modified)
            with build_opener(_HttpRedirects()).open(request, timeout=TIMEOUT) as response:
                body = response.read(MAX_FEED_BYTES + 1)
                if len(body) > MAX_FEED_BYTES:
                    raise FetchFailed(FetchOutcome.TOO_LARGE)
                if response.geturl() != request.full_url:
                    return FetchAnswer(response.status, body)
                return FetchAnswer(
                    response.status, body, response.headers.get("ETag", ""),
                    response.headers.get("Last-Modified", ""),
                )  # fmt: skip
        except HTTPError as error:
            with error:
                return FetchAnswer(error.code)
        except OSError, HTTPException, ValueError:
            raise FetchFailed(FetchOutcome.NETWORK) from None


def feed_fetcher() -> FeedFetcher:
    return UrlFeedFetcher()


class PictureRefused(Exception):
    """An address or an answer the app does not take. It never says which address."""


class PictureFetcher(Protocol):
    def fetch(self, url: str) -> bytes:
        """The bytes of the picture. Any exception means that it was not loaded."""
        ...


class _TimedSocket(socket.socket):
    """Each read gets only what is left of the time for the whole picture: a time limit of the
    socket alone starts again with every byte a slow site sends."""

    seconds_left: Callable[[], float]

    def recv_into(self, *args: Any, **kwargs: Any) -> int:
        self.settimeout(self.seconds_left())
        return super().recv_into(*args, **kwargs)


class _TimedTlsSocket(ssl.SSLSocket):
    seconds_left: Callable[[], float]

    def recv_into(self, *args: Any, **kwargs: Any) -> int:
        self.settimeout(self.seconds_left())
        return super().recv_into(*args, **kwargs)


class UrlPictureFetcher:
    """Never from this computer or the local network, whatever a name or a redirect leads to:
    the app looks a name up itself and connects to an address it has checked. `http.client` is
    used directly, so no proxy, cookie, `Referer` or other scheme can come in."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._tls: ssl.SSLContext | None = None
        self._making_tls = Lock()

    def _tls_context(self) -> ssl.SSLContext:
        """Made on first use, once for all threads: it reads every certificate of Windows."""
        with self._making_tls:
            if self._tls is None:
                context = ssl.create_default_context()
                context.sslsocket_class = _TimedTlsSocket
                self._tls = context
            return self._tls

    def fetch(self, url: str) -> bytes:
        deadline = self._clock() + TIMEOUT

        def seconds_left() -> float:
            left = deadline - self._clock()
            if left <= 0:
                raise TimeoutError
            return left

        for _ in range(MAX_REDIRECTS + 1):
            url = public_image_url(url)
            if not url:
                raise PictureRefused
            with (
                closing(self._connection(url)) as connection,
                self._ask(connection, url, seconds_left) as response,
            ):
                if response.status not in _REDIRECTS:
                    return _read_picture(response)
                location = response.getheader("Location")
            if not location:
                raise PictureRefused
            # http.client reads a header as Latin-1: this gives back the bytes the site sent.
            url = urljoin(url, quote(location, encoding="iso-8859-1", safe=string.punctuation))
        raise PictureRefused

    def _connection(self, url: str) -> HTTPConnection:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme == "https":
            return HTTPSConnection(host, parts.port or 443, context=self._tls_context())
        return HTTPConnection(host, parts.port or 80)

    def _ask(
        self, connection: HTTPConnection, url: str, seconds_left: Callable[[], float]
    ) -> HTTPResponse:
        # Given its socket, the connection never looks the name up again by itself.
        connection.sock = _connect(connection.host, connection.port, seconds_left)
        parts = urlsplit(url)
        if parts.scheme == "https":
            tls = self._tls_context().wrap_socket(connection.sock, server_hostname=connection.host)
            connection.sock = tls
            cast("_TimedTlsSocket", tls).seconds_left = seconds_left
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        headers = {"User-Agent": USER_AGENT, "Accept": "image/*", "Connection": "close"}
        connection.request("GET", iri_to_uri(target), headers=headers)
        return connection.getresponse()


def _connect(host: str, port: int, seconds_left: Callable[[], float]) -> socket.socket:
    """Look the name up once and connect to one of the addresses found, all of them public."""
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not all(is_public_ip(ip_address(address[0])) for *_, address in found):
        raise PictureRefused
    problem = OSError("no address")
    for tried, (family, kind, protocol, _, address) in enumerate(found):
        sock = _TimedSocket(family, kind, protocol)
        sock.seconds_left = seconds_left
        try:
            # One that never answers, as IPv6 on a network where it does not work, must leave
            # time for the others.
            sock.settimeout(seconds_left() / (len(found) - tried))
            sock.connect(address)
            sock.settimeout(seconds_left())
        except OSError as error:
            sock.close()
            problem = error
        else:
            return sock
    raise problem


def _read_picture(response: HTTPResponse) -> bytes:
    if response.status != 200 or (response.length or 0) > media.MAX_FILE_SIZE:
        raise PictureRefused
    data = bytearray()
    while piece := response.read(_PIECE):
        data += piece
        if len(data) > media.MAX_FILE_SIZE:
            raise PictureRefused
    if response.length:  # the site stopped before the end it had announced
        raise PictureRefused
    return bytes(data)


def picture_fetcher() -> PictureFetcher:
    return UrlPictureFetcher()
