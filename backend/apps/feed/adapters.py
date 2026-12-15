"""The owner-requested RSS/Atom HTTP exchange."""

from dataclasses import dataclass
from http.client import HTTPException
from typing import Any, Protocol
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.utils.encoding import iri_to_uri

from apps.feed.models import FetchOutcome

MAX_FEED_BYTES = 5 * 1024 * 1024
TIMEOUT = 20
USER_AGENT = "Mozilla/5.0 (compatible; PersonalVault feed reader)"
ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8"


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
