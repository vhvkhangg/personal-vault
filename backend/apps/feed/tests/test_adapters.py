from collections.abc import Callable
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.request import BaseHandler, OpenerDirector, Request, build_opener

import pytest

from apps.feed.adapters import FetchAnswer, UrlFeedFetcher
from apps.feed.models import FetchOutcome

URL = "https://example.test/feed"


class Response(BytesIO):
    def __init__(self, body: bytes, *, status: int, headers: Message, url: str = URL) -> None:
        super().__init__(body)
        self.status = status
        self.code = status
        self.msg = "Fixture response"
        self.headers = headers
        self.url = url
        self.read_size = 0

    def read(self, size: int | None = -1) -> bytes:
        self.read_size = -1 if size is None else size
        return super().read(size)

    def info(self) -> Message:
        return self.headers

    def geturl(self) -> str:
        return self.url


@pytest.fixture
def install_open(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[tuple[Request, float]]]:
    def install(response: Response | Exception) -> list[tuple[Request, float]]:
        calls: list[tuple[Request, float]] = []

        def open_request(self: OpenerDirector, request: Request, *, timeout: float) -> Response:
            calls.append((request, timeout))
            if isinstance(response, Exception):
                raise response
            return response

        monkeypatch.setattr(OpenerDirector, "open", open_request)
        return calls

    return install


def test_adapter_sends_only_expected_get_headers_and_limits_read(
    install_open: Callable[..., list[tuple[Request, float]]],
) -> None:
    headers = Message()
    headers["ETag"] = '"current"'
    headers["Last-Modified"] = "Mon, 14 Dec 2026 06:00:00 GMT"
    response = Response(b"feed bytes", status=200, headers=headers)
    calls = install_open(response)
    answer = UrlFeedFetcher().fetch(URL, etag='"before"', last_modified="yesterday")
    ((request, timeout),) = calls
    assert (request.get_method(), request.data, timeout) == ("GET", None, 20)
    assert {name.lower(): value for name, value in request.header_items()} == {
        "user-agent": "Mozilla/5.0 (compatible; PersonalVault feed reader)",
        "accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8",
        "if-none-match": '"before"',
        "if-modified-since": "yesterday",
    }
    assert (answer.status, answer.body, answer.etag, answer.last_modified) == (
        200, b"feed bytes", '"current"', "Mon, 14 Dec 2026 06:00:00 GMT",
    )  # fmt: skip
    assert response.read_size == 5 * 1024 * 1024 + 1
    assert response.closed


def test_adapter_encodes_vietnamese_path_and_preserves_percent_escapes(
    install_open: Callable[..., list[tuple[Request, float]]],
) -> None:
    calls = install_open(Response(b"feed", status=200, headers=Message()))
    UrlFeedFetcher().fetch(
        "https://example.test/rss/thời-sự.rss?tag=mới&raw=a%2Fb", etag="", last_modified=""
    )
    ((request, _),) = calls
    assert request.selector == ("/rss/th%E1%BB%9Di-s%E1%BB%B1.rss?tag=m%E1%BB%9Bi&raw=a%2Fb")


@pytest.mark.parametrize("status", [304, 403, 500])
def test_http_status_is_an_answer_without_reading_the_error_body(
    status: int, install_open: Callable[..., list[tuple[Request, float]]]
) -> None:
    body = Response(b"ignored", status=status, headers=Message())
    error = HTTPError(URL, status, "response", body.headers, body)
    install_open(error)
    answer = UrlFeedFetcher().fetch(URL, etag="", last_modified="")
    assert answer.status == status
    assert answer.body == b""
    assert body.closed
    assert body.read_size == 0


@pytest.mark.parametrize(
    ("problem", "outcome"),
    [
        (URLError("synthetic DNS error"), FetchOutcome.NETWORK),
        (TimeoutError(), FetchOutcome.NETWORK),
        (
            Response(b"a" * (5 * 1024 * 1024 + 1), status=200, headers=Message()),
            FetchOutcome.TOO_LARGE,
        ),
    ],
)
def test_network_and_size_failures_have_distinct_outcomes(
    problem: Exception | Response,
    outcome: FetchOutcome,
    install_open: Callable[..., list[tuple[Request, float]]],
) -> None:
    from apps.feed.adapters import FetchFailed

    install_open(problem)
    with pytest.raises(FetchFailed) as caught:
        UrlFeedFetcher().fetch(URL, etag="", last_modified="")
    assert caught.value.outcome == outcome


@pytest.mark.parametrize("another_redirect", [True, False])
def test_redirects_isolate_validators_and_allow_only_http(
    monkeypatch: pytest.MonkeyPatch, another_redirect: bool
) -> None:
    from apps.feed import adapters

    calls: list[Request] = []
    redirected = "https://redirected.example.test/next"

    class FixtureTransport(BaseHandler):
        handler_order = 0

        def https_open(self, request: Request) -> Response:
            calls.append(request)
            headers = Message()
            if request.full_url == URL:
                headers["Location"] = redirected
                return Response(b"", status=302, headers=headers)
            if another_redirect:
                headers["Location"] = "ftp://example.test/feed"
                return Response(b"", status=302, headers=headers, url=redirected)
            headers["ETag"] = '"other-origin"'
            headers["Last-Modified"] = "Tue, 15 Dec 2026 02:30:00 GMT"
            return Response(b"feed", status=200, headers=headers, url=redirected)

        def ftp_open(self, request: Request) -> Response:
            calls.append(request)
            return Response(b"unexpected", status=200, headers=Message())

    def build(*handlers: BaseHandler) -> OpenerDirector:
        return build_opener(*handlers, FixtureTransport())

    monkeypatch.setattr(adapters, "build_opener", build)
    answer = UrlFeedFetcher().fetch(URL, etag='"original"', last_modified="original date")
    assert [request.full_url for request in calls] == [URL, redirected]
    assert calls[0].get_header("If-none-match") == '"original"'
    assert calls[1].get_header("If-none-match") is None
    assert calls[1].get_header("If-modified-since") is None
    assert answer == (FetchAnswer(302) if another_redirect else FetchAnswer(200, b"feed"))
