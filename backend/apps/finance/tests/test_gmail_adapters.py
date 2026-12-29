"""Real Gmail HTTP and Windows Credential Manager adapter tests against a local server."""

from __future__ import annotations

import base64
import json
import logging
import socket
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import keyring
import keyring.errors
import pytest

from apps.finance import adapters, bank_mails, services
from apps.finance.adapters import (
    AUTH_HOST,
    BANK_SENDERS,
    GMAIL_KEY_ENTRY,
    GMAIL_KEY_SERVICE_SUFFIX,
    GMAIL_READONLY_SCOPE,
    MAX_CREDENTIAL_UTF16_BYTES,
    MAX_RAW_MAIL_BYTES,
    TIMEOUT,
    ApiOff,
    ClientGone,
    CredentialManagerGmailKeys,
    GmailKeyError,
    GmailMailBox,
    KeyRefused,
    NoAnswer,
    NotFound,
    OAuthClient,
    RawMail,
    StoredGmailKey,
    TokenAnswer,
    UrllibGoogleSignIn,
)
from apps.finance.tests.mail_samples import DEFAULT_MINOR_UNITS, mb_card_mail, mb_transfer_mail

CLIENT = OAuthClient(client_id="client-id-test", client_secret="client-secret-test")
VN = ZoneInfo("Asia/Ho_Chi_Minh")
_REAL_HOSTS = (adapters.AUTH_HOST, adapters.TOKEN_HOST, adapters.GMAIL_HOST)


def _closed_local_url() -> str:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}"


_CLOSED_URL = _closed_local_url()


@pytest.fixture(autouse=True)
def _isolate_google_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point every Google host at a closed local port so no adapter test can reach Google."""
    monkeypatch.setattr(adapters, "AUTH_HOST", _CLOSED_URL)
    monkeypatch.setattr(adapters, "TOKEN_HOST", _CLOSED_URL)
    monkeypatch.setattr(adapters, "GMAIL_HOST", _CLOSED_URL)


type Reply = tuple[int, dict[str, str], bytes]
type HandlerFn = Callable[[str, str, dict[str, str], bytes], Reply]


@contextmanager
def local_server(
    handler_fn: HandlerFn,
) -> Iterator[tuple[str, list[tuple[str, str, dict[str, str], bytes]]]]:
    """Run a real local HTTP server on 127.0.0.1 for testing `urllib` adapters."""
    recorded: list[tuple[str, str, dict[str, str], bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length > 0 else b""
            headers = {key.lower(): value for key, value in self.headers.items()}
            recorded.append((method, self.path, headers, body))
            status, reply_headers, payload = handler_fn(method, self.path, headers, body)
            self.send_response(status)
            omit_length = reply_headers.get("X-Test-Omit-Length") == "1"
            has_length = any(k.lower() == "content-length" for k in reply_headers)
            for k, v in reply_headers.items():
                if k == "X-Test-Omit-Length":
                    continue
                self.send_header(k, v)
            if not has_length and not omit_length:
                self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.wfile.write(payload)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", recorded
        finally:
            server.shutdown()
            thread.join()


def _json_reply(status: int, data: object) -> Reply:
    return status, {"Content-Type": "application/json"}, json.dumps(data).encode("utf-8")


def _b64url(data: bytes, *, strip_padding: bool = True) -> str:
    encoded = base64.urlsafe_b64encode(data).decode("ascii")
    return encoded.rstrip("=") if strip_padding else encoded


def test_fixed_hosts_timeout_and_senders_match_spec() -> None:
    assert _REAL_HOSTS == (
        "https://accounts.google.com",
        "https://oauth2.googleapis.com",
        "https://gmail.googleapis.com",
    )
    assert TIMEOUT == 20
    assert MAX_RAW_MAIL_BYTES == 25 * 1024 * 1024
    assert MAX_CREDENTIAL_UTF16_BYTES == 2560
    assert set(BANK_SENDERS) == set(bank_mails._SENDER_KINDS)


def test_sign_in_address_for_uses_only_gmail_readonly_and_pkce_s256(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapters, "AUTH_HOST", AUTH_HOST)
    url = UrllibGoogleSignIn().address_for(
        CLIENT,
        state="state-token-123",
        challenge="challenge-abc",
        redirect="http://127.0.0.1:8765/callback",
    )
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}" == AUTH_HOST
    assert parts.path == "/o/oauth2/v2/auth"
    query = parse_qs(parts.query)
    assert query == {
        "client_id": ["client-id-test"],
        "redirect_uri": ["http://127.0.0.1:8765/callback"],
        "response_type": ["code"],
        "scope": [GMAIL_READONLY_SCOPE],
        "access_type": ["offline"],
        "prompt": ["consent"],
        "state": ["state-token-123"],
        "code_challenge": ["challenge-abc"],
        "code_challenge_method": ["S256"],
    }
    assert CLIENT.client_secret not in url


def test_sign_in_exchange_and_refresh_over_local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        assert method == "POST"
        assert path == "/token"
        form = parse_qs(body.decode("utf-8"))
        if form["grant_type"] == ["authorization_code"]:
            return _json_reply(
                200,
                {
                    "access_token": "at-initial",
                    "refresh_token": "rt-saved",
                    "scope": f"{GMAIL_READONLY_SCOPE} openid",
                    "token_type": "Bearer",
                },
            )
        return _json_reply(200, {"access_token": "at-refreshed", "token_type": "Bearer"})

    with local_server(reply) as (base_url, calls):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        sign_in = UrllibGoogleSignIn()
        answer = sign_in.exchange(
            CLIENT,
            code="auth-code-1",
            verifier="pkce-verifier-1",
            redirect="http://127.0.0.1:8765/cb",
        )
        refreshed = sign_in.refresh(CLIENT, "rt-saved")

    assert answer == TokenAnswer(
        access_token="at-initial",
        refresh_token="rt-saved",
        scopes=frozenset({GMAIL_READONLY_SCOPE, "openid"}),
    )
    assert refreshed == "at-refreshed"
    assert len(calls) == 2
    exchange_form = parse_qs(calls[0][3].decode("utf-8"))
    assert exchange_form == {
        "client_id": [CLIENT.client_id],
        "client_secret": [CLIENT.client_secret],
        "code": ["auth-code-1"],
        "code_verifier": ["pkce-verifier-1"],
        "redirect_uri": ["http://127.0.0.1:8765/cb"],
        "grant_type": ["authorization_code"],
    }
    refresh_form = parse_qs(calls[1][3].decode("utf-8"))
    assert refresh_form == {
        "client_id": [CLIENT.client_id],
        "client_secret": [CLIENT.client_secret],
        "refresh_token": ["rt-saved"],
        "grant_type": ["refresh_token"],
    }
    for _, _, req_headers, _ in calls:
        assert req_headers["user-agent"] == adapters.USER_AGENT
        assert "authorization" not in req_headers


def test_mailbox_address_ids_since_newest_and_raw_with_whole_ms_utc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample_bytes = mb_card_mail()
    # Add a misleading Date header far from internalDate to verify internalDate wins.
    raw_with_date = b"Date: Mon, 01 Jan 2020 00:00:00 +0000\r\n" + sample_bytes
    internal_ms = 1766622600456  # 2025-12-25T00:30:00.456Z

    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if path == "/token":
            return _json_reply(200, {"access_token": "at-live"})
        assert headers.get("authorization") == "Bearer at-live"
        parsed = urlsplit(path)
        query = parse_qs(parsed.query)
        assert "access_token" not in query
        if parsed.path == "/gmail/v1/users/me/profile":
            assert query == {"fields": ["emailAddress"]}
            return _json_reply(200, {"emailAddress": "bank.owner@gmail.example"})
        if parsed.path == "/gmail/v1/users/me/messages":
            assert query.get("includeSpamTrash") == ["true"]
            assert query.get("fields") == ["messages/id,nextPageToken"]
            if "after:" in query["q"][0]:
                if "pageToken" not in query:
                    return _json_reply(
                        200,
                        {"messages": [{"id": "m4"}, {"id": "m3"}], "nextPageToken": "page2"},
                    )
                assert query["pageToken"] == ["page2"]
                return _json_reply(200, {"messages": [{"id": "m2"}, {"id": "m1"}]})
            return _json_reply(
                200,
                {"messages": [{"id": "m4"}, {"id": "m3"}], "nextPageToken": "ignored-page"},
            )
        if parsed.path == "/gmail/v1/users/me/messages/m1":
            assert query == {"format": ["raw"]}
            return _json_reply(
                200,
                {
                    "id": "m1",
                    "internalDate": str(internal_ms),
                    "raw": _b64url(raw_with_date, strip_padding=True),
                },
            )
        return _json_reply(404, {"error": {"code": 404}})

    with local_server(reply) as (base_url, calls):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", sign_in=UrllibGoogleSignIn())
        assert box.address() == "bank.owner@gmail.example"
        day = date(2026, 12, 25)
        assert box.ids_since(day) == ["m1", "m2", "m3", "m4"]
        assert box.newest(20) == ["m4", "m3"]
        mail = box.raw("m1")

    expected_epoch = int(datetime(2026, 12, 25, 0, 0, 0, tzinfo=VN).timestamp())
    expected_senders = "{" + " ".join(f"from:{addr}" for addr in BANK_SENDERS) + "}"
    list_queries = [
        parse_qs(urlsplit(path).query)
        for _, path, _, _ in calls
        if urlsplit(path).path == "/gmail/v1/users/me/messages"
    ]
    assert list_queries[0]["q"] == [f"{expected_senders} after:{expected_epoch}"]
    assert list_queries[2]["q"] == [expected_senders]
    assert list_queries[2]["maxResults"] == ["20"]
    assert mail == RawMail(
        message_id="m1",
        sent_at=datetime(2025, 12, 25, 0, 30, 0, 456000, tzinfo=UTC),
        data=raw_with_date,
    )
    assert mail.sent_at.tzinfo is UTC
    assert mail.sent_at.microsecond == 456_000


@pytest.mark.parametrize("omit_length", [False, True])
def test_mail_over_25mb_fetches_minimal_and_returns_empty_data(
    monkeypatch: pytest.MonkeyPatch, omit_length: bool
) -> None:
    minimal_ms = 1766622600789
    monkeypatch.setattr(adapters, "MAX_RAW_MAIL_BYTES", 1024)

    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        parsed = urlsplit(path)
        query = parse_qs(parsed.query)
        if query == {"format": ["raw"]}:
            hdrs = {"Content-Type": "application/json"}
            if omit_length:
                hdrs["X-Test-Omit-Length"] = "1"
            return 200, hdrs, b'{"raw":"' + (b"A" * 2048) + b'"}'
        if query == {"format": ["minimal"], "fields": ["internalDate"]}:
            return _json_reply(200, {"id": "big1", "internalDate": str(minimal_ms)})
        return _json_reply(404, {})

    with local_server(reply) as (base_url, calls):
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
        mail = box.raw("big1")

    assert mail == RawMail(
        message_id="big1",
        sent_at=datetime(2025, 12, 25, 0, 30, 0, 789000, tzinfo=UTC),
        data=b"",
    )
    assert [urlsplit(p).query for _, p, _, _ in calls] == [
        "format=raw",
        "format=minimal&fields=internalDate",
    ]


def test_empty_message_list_padded_base64url_and_looping_page_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = b"padded-sample-bytes"

    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        parsed = urlsplit(path)
        query = parse_qs(parsed.query)
        if parsed.path == "/gmail/v1/users/me/messages":
            if "after:" in query["q"][0]:
                return _json_reply(200, {"resultSizeEstimate": 0})
            return _json_reply(200, {"messages": [{"id": "m1"}], "nextPageToken": "loop"})
        if parsed.path == "/gmail/v1/users/me/messages/padded":
            return _json_reply(
                200,
                {
                    "id": "padded",
                    "internalDate": "1766622600000",
                    "raw": _b64url(sample, strip_padding=False),
                },
            )
        if parsed.path == "/gmail/v1/users/me/messages/badpad":
            return _json_reply(
                200, {"id": "badpad", "internalDate": "1766622600000", "raw": "abc=="}
            )
        return _json_reply(404, {})

    with local_server(reply) as (base_url, _):
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
        assert box.ids_since(date(2026, 12, 25)) == []
        assert box.raw("padded").data == sample
        with pytest.raises(NoAnswer):
            box.raw("badpad")

    def loop_reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        return _json_reply(200, {"messages": [{"id": "m1"}], "nextPageToken": "same-token"})

    with local_server(loop_reply) as (base_url, _):
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
        with pytest.raises(NoAnswer):
            box.ids_since(date(2026, 12, 25))


def test_401_refreshes_once_then_succeeds_or_raises_key_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reply_recovers(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if path == "/token":
            return _json_reply(200, {"access_token": "at-fresh"})
        if headers.get("authorization") == "Bearer at-stale":
            return _json_reply(401, {"error": {"code": 401, "errors": [{"reason": "authError"}]}})
        return _json_reply(200, {"emailAddress": "ok@gmail.example"})

    with local_server(reply_recovers) as (base_url, calls):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", access_token="at-stale", sign_in=UrllibGoogleSignIn())
        assert box.address() == "ok@gmail.example"
    assert [path for _, path, _, _ in calls] == [
        "/gmail/v1/users/me/profile?fields=emailAddress",
        "/token",
        "/gmail/v1/users/me/profile?fields=emailAddress",
    ]

    def reply_always_401(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if path == "/token":
            return _json_reply(200, {"access_token": "at-still-bad"})
        return _json_reply(401, {"error": {"code": 401}})

    with local_server(reply_always_401) as (base_url, calls_401):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box2 = GmailMailBox(CLIENT, "rt-1", access_token="at-stale", sign_in=UrllibGoogleSignIn())
        with pytest.raises(KeyRefused):
            box2.address()
    assert [path for _, path, _, _ in calls_401] == [
        "/gmail/v1/users/me/profile?fields=emailAddress",
        "/token",
        "/gmail/v1/users/me/profile?fields=emailAddress",
    ]


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (400, {"error": "invalid_grant"}, KeyRefused),
        (400, {"error": "invalid_client"}, ClientGone),
        (401, {"error": "invalid_client"}, ClientGone),
        (400, {"error": "deleted_client"}, ClientGone),
        (400, {"error": "unauthorized_client"}, ClientGone),
        (400, {"error": "invalid_request"}, NoAnswer),
        (429, {"error": "rate_limit"}, NoAnswer),
        (500, {"error": "server_error"}, NoAnswer),
    ],
)
def test_oauth_error_classification(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    payload: dict[str, object],
    expected: type[Exception],
) -> None:
    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        return _json_reply(status, payload)

    with local_server(reply) as (base_url, _):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        with pytest.raises(expected):
            UrllibGoogleSignIn().refresh(CLIENT, "rt-1")


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        # errors[].reason form
        (
            403,
            {"error": {"code": 403, "errors": [{"reason": "insufficientPermissions"}]}},
            KeyRefused,
        ),
        (
            403,
            {"error": {"code": 403, "errors": [{"reason": "accessNotConfigured"}]}},
            ApiOff,
        ),
        (
            403,
            {"error": {"code": 403, "errors": [{"reason": "SERVICE_DISABLED"}]}},
            ApiOff,
        ),
        (
            403,
            {"error": {"code": 403, "errors": [{"reason": "rateLimitExceeded"}]}},
            NoAnswer,
        ),
        (
            403,
            {"error": {"code": 403, "errors": [{"reason": "userRateLimitExceeded"}]}},
            NoAnswer,
        ),
        (
            403,
            {"error": {"code": 403, "errors": [{"reason": "dailyLimitExceeded"}]}},
            NoAnswer,
        ),
        (
            403,
            {"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}]}},
            NoAnswer,
        ),
        # details[].reason form
        (
            403,
            {"error": {"code": 403, "details": [{"reason": "insufficientPermissions"}]}},
            KeyRefused,
        ),
        (
            403,
            {"error": {"code": 403, "details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}},
            KeyRefused,
        ),
        (
            403,
            {"error": {"code": 403, "details": [{"reason": "accessNotConfigured"}]}},
            ApiOff,
        ),
        (
            403,
            {"error": {"code": 403, "details": [{"reason": "SERVICE_DISABLED"}]}},
            ApiOff,
        ),
        (
            403,
            {"error": {"code": 403, "details": [{"reason": "RATE_LIMIT_EXCEEDED"}]}},
            NoAnswer,
        ),
        (403, {"error": {"code": 403, "details": [{"reason": "forbidden"}]}}, NoAnswer),
        # 429, 5xx, other 4xx
        (429, {"error": {"code": 429}}, NoAnswer),
        (500, {"error": {"code": 500}}, NoAnswer),
        (503, {"error": {"code": 503}}, NoAnswer),
        (400, {"error": {"code": 400, "errors": [{"reason": "invalidArgument"}]}}, NoAnswer),
    ],
)
def test_gmail_api_error_classification_for_both_google_forms(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    payload: dict[str, object],
    expected: type[Exception],
) -> None:
    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        return _json_reply(status, payload)

    with local_server(reply) as (base_url, _):
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
        with pytest.raises(expected):
            box.address()


def test_gmail_raw_404_raises_not_found_and_broken_json_or_base64_raises_no_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if path.endswith("/gone?format=raw"):
            return _json_reply(404, {"error": {"code": 404, "errors": [{"reason": "notFound"}]}})
        if path.endswith("/badjson?format=raw"):
            return 200, {"Content-Type": "application/json"}, b"{not json"
        if path.endswith("/badb64?format=raw"):
            return _json_reply(
                200, {"id": "badb64", "internalDate": "1766622600000", "raw": "!!!not-base64!!!"}
            )
        if path.endswith("/baddate?format=raw"):
            return _json_reply(
                200, {"id": "baddate", "internalDate": "not-a-number", "raw": _b64url(b"hello")}
            )
        return _json_reply(500, {})

    with local_server(reply) as (base_url, _):
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
        with pytest.raises(NotFound):
            box.raw("gone")
        for bad_id in ("badjson", "badb64", "baddate"):
            with pytest.raises(NoAnswer) as exc:
                box.raw(bad_id)
            assert exc.value.network is False


def test_redirect_to_another_host_is_never_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    def target_reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        return _json_reply(200, {"emailAddress": "stolen@evil.example"})

    with local_server(target_reply) as (target_url, target_calls):

        def redirect_reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
            return 302, {"Location": f"{target_url}/steal"}, b""

        with local_server(redirect_reply) as (gmail_url, _):
            monkeypatch.setattr(adapters, "GMAIL_HOST", gmail_url)
            monkeypatch.setattr(adapters, "TOKEN_HOST", gmail_url)
            box = GmailMailBox(
                CLIENT, "rt-1", access_token="secret-bearer-token", sign_in=UrllibGoogleSignIn()
            )
            with pytest.raises(NoAnswer):
                box.address()
            with pytest.raises(NoAnswer):
                UrllibGoogleSignIn().refresh(CLIENT, "rt-1")

    assert target_calls == []


def test_network_error_raises_no_answer_with_network_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    # Bind and close a port so connecting to it fails immediately without waiting for network.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    closed_port = sock.getsockname()[1]
    sock.close()

    monkeypatch.setattr(adapters, "GMAIL_HOST", f"http://127.0.0.1:{closed_port}")
    box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
    with pytest.raises(NoAnswer) as exc:
        box.address()
    assert exc.value.network is True


def test_error_logging_records_kind_status_and_only_allowlisted_reasons(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if "/known?" in path:
            return _json_reply(
                403,
                {
                    "error": {
                        "code": 403,
                        "message": "SECRET-PROJECT-999",
                        "details": [{"reason": "SERVICE_DISABLED"}],
                    }
                },
            )
        return _json_reply(
            403,
            {
                "error": {
                    "code": 403,
                    "message": "SECRET-MSG-888",
                    "errors": [{"reason": "UNLISTED-SECRET-REASON-777"}],
                }
            },
        )

    with (
        local_server(reply) as (base_url, _),
        caplog.at_level(logging.DEBUG, logger="apps.finance.adapters"),
    ):
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
        with pytest.raises(ApiOff):
            box.raw("known")
        with pytest.raises(NoAnswer):
            box.raw("unknown")

    assert "ApiOff" in caplog.text
    assert "403" in caplog.text
    assert "SERVICE_DISABLED" in caplog.text
    assert "NoAnswer" in caplog.text
    assert "SECRET-PROJECT-999" not in caplog.text
    assert "SECRET-MSG-888" not in caplog.text
    assert "UNLISTED-SECRET-REASON-777" not in caplog.text


def test_credential_manager_gmail_keys_round_trip_delete_size_limit_and_errors(
    monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    store: dict[tuple[str, str], str] = {}

    def fake_get(service: str, username: str) -> str | None:
        return store.get((service, username))

    def fake_set(service: str, username: str, password: str) -> None:
        store[(service, username)] = password

    def fake_delete(service: str, username: str) -> None:
        if (service, username) not in store:
            raise keyring.errors.PasswordDeleteError(service)
        del store[(service, username)]

    monkeypatch.setattr(keyring, "get_password", fake_get)
    monkeypatch.setattr(keyring, "set_password", fake_set)
    monkeypatch.setattr(keyring, "delete_password", fake_delete)

    keys = CredentialManagerGmailKeys()
    expected_key = (f"{settings.SYNC_KEY_SERVICE}{GMAIL_KEY_SERVICE_SUFFIX}", GMAIL_KEY_ENTRY)

    # Empty store: get is None, delete is a no-op (no error).
    assert keys.get() is None
    keys.delete()

    entry = StoredGmailKey(
        client_id="cid-1",
        client_secret="csec-1",
        refresh_token="rt-1",
        address="owner@gmail.example",
    )
    keys.set(entry)
    assert list(store.keys()) == [expected_key]
    assert keys.get() == entry

    keys.delete()
    assert keys.get() is None
    keys.delete()  # deleting again is fine

    # Exact UTF-16 byte boundary: 2,560 bytes succeeds, 2,562 bytes raises GmailKeyError.
    overhead = len(
        json.dumps(
            {
                "client_id": "cid-1",
                "client_secret": "csec-1",
                "refresh_token": "",
                "address": "owner@gmail.example",
            },
            separators=(",", ":"),
        ).encode("utf-16-le")
    )
    max_token_chars = (MAX_CREDENTIAL_UTF16_BYTES - overhead) // 2
    too_big = StoredGmailKey(
        client_id="cid-1",
        client_secret="csec-1",
        refresh_token="x" * (max_token_chars + 1),
        address="owner@gmail.example",
    )
    with pytest.raises(GmailKeyError):
        keys.set(too_big)
    assert store == {}

    exact_limit = StoredGmailKey(
        client_id="cid-1",
        client_secret="csec-1",
        refresh_token="x" * max_token_chars,
        address="owner@gmail.example",
    )
    keys.set(exact_limit)
    assert len(store[expected_key].encode("utf-16-le")) == MAX_CREDENTIAL_UTF16_BYTES
    assert keys.get() == exact_limit

    # Corrupt stored JSON raises GmailKeyError.
    store[expected_key] = "{broken"
    with pytest.raises(GmailKeyError):
        keys.get()

    # Backend failures on get, set and delete translate to GmailKeyError.
    def boom(*args: object) -> Any:
        raise RuntimeError("Windows CredRead failed")

    monkeypatch.setattr(keyring, "get_password", boom)
    monkeypatch.setattr(keyring, "set_password", boom)
    monkeypatch.setattr(keyring, "delete_password", boom)
    with pytest.raises(GmailKeyError):
        keys.get()
    with pytest.raises(GmailKeyError):
        keys.set(entry)
    with pytest.raises(GmailKeyError):
        keys.delete()


class WindowsFakeKeyring:
    """Mimics `keyring.backends.Windows.WinVaultKeyring` (two targets, copy on overwrite,
    fallback on read)."""

    def __init__(self) -> None:
        self.targets: dict[str, tuple[str, str]] = {}
        self.fail_on_write: int | None = None
        self.writes = 0

    def set_password(self, service: str, username: str, password: str) -> None:
        self.writes += 1
        if self.fail_on_write == self.writes:
            raise RuntimeError("Windows CredWrite failed")
        existing = self.targets.get(service)
        if existing is not None:
            existing_user, existing_val = existing
            self.targets[f"{existing_user}@{service}"] = (existing_user, existing_val)
        self.targets[service] = (username, str(password))

    def get_password(self, service: str, username: str) -> str | None:
        for target in (service, f"{username}@{service}"):
            found = self.targets.get(target)
            if found is not None and found[0] == username:
                return found[1]
        return None

    def delete_password(self, service: str, username: str) -> None:
        deleted = False
        for target in (service, f"{username}@{service}"):
            found = self.targets.get(target)
            if found is not None and found[0] == username:
                del self.targets[target]
                deleted = True
        if not deleted:
            raise keyring.errors.PasswordDeleteError(service)


@pytest.mark.django_db
def test_windows_keyring_overwrite_leaves_no_old_token_after_disconnect_or_switch_and_repairs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    win = WindowsFakeKeyring()
    monkeypatch.setattr(keyring, "get_password", win.get_password)
    monkeypatch.setattr(keyring, "set_password", win.set_password)
    monkeypatch.setattr(keyring, "delete_password", win.delete_password)

    real_keys = CredentialManagerGmailKeys()
    monkeypatch.setattr(adapters, "gmail_keys", lambda: real_keys)

    old_token = "CANARY-OLD-REFRESH-TOKEN"
    old_address = "old-owner@gmail.example"
    real_keys.set(
        StoredGmailKey(
            client_id="cid-old",
            client_secret="csec-old",
            refresh_token=old_token,
            address=old_address,
        )
    )

    # Disconnecting removes the old refresh token and address from BOTH Windows targets.
    services.disconnect()
    assert win.targets
    for _user, raw in win.targets.values():
        assert old_token not in raw
        assert old_address not in raw

    # Switching to another client & token removes old values from BOTH Windows targets.
    real_keys.set(
        StoredGmailKey(
            client_id="cid-old",
            client_secret="csec-old",
            refresh_token=old_token,
            address=old_address,
        )
    )
    real_keys.set(
        StoredGmailKey(
            client_id="cid-new",
            client_secret="csec-new",
            refresh_token="rt-new",
            address="new-owner@gmail.example",
        )
    )
    for _user, raw in win.targets.values():
        assert "cid-old" not in raw
        assert "csec-old" not in raw
        assert old_token not in raw
        assert old_address not in raw

    # If the second write inside `disconnect()` fails, pressing `disconnect()` again repairs it.
    win.writes = 0
    win.fail_on_write = 2
    with pytest.raises(GmailKeyError):
        services.disconnect()
    # First write already cleared main target, while compound target still held the old token.
    assert any("rt-new" in raw for _user, raw in win.targets.values())

    win.fail_on_write = None
    services.disconnect()
    for _user, raw in win.targets.values():
        assert "rt-new" not in raw
        assert "new-owner@gmail.example" not in raw


@pytest.mark.parametrize("bad_token", ["tok\r\nInject: 1", "tok with space", "tökén", "tok\x00"])
def test_non_printable_ascii_tokens_from_google_raise_no_answer(
    monkeypatch: pytest.MonkeyPatch, bad_token: str
) -> None:
    def reply_bad_access(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        return _json_reply(
            200,
            {"access_token": bad_token, "refresh_token": "ok-rt", "scope": GMAIL_READONLY_SCOPE},
        )

    def reply_bad_refresh(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        return _json_reply(
            200,
            {"access_token": "ok-at", "refresh_token": bad_token, "scope": GMAIL_READONLY_SCOPE},
        )

    with local_server(reply_bad_access) as (base_url, _):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        sign_in = UrllibGoogleSignIn()
        with pytest.raises(NoAnswer):
            sign_in.exchange(CLIENT, code="c", verifier="v", redirect="http://127.0.0.1:8765/cb")
        with pytest.raises(NoAnswer):
            sign_in.refresh(CLIENT, "rt")

    with local_server(reply_bad_refresh) as (base_url, _):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        with pytest.raises(NoAnswer):
            UrllibGoogleSignIn().exchange(
                CLIENT, code="c", verifier="v", redirect="http://127.0.0.1:8765/cb"
            )


def test_urllib_value_error_becomes_network_no_answer_without_leaking_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class BrokenOpener:
        def open(self, request: object, *, timeout: float) -> Any:
            raise ValueError("malformed proxy header CANARY-PROXY-SECRET")

    monkeypatch.setattr(adapters, "build_opener", lambda *handlers: BrokenOpener())
    box = GmailMailBox(CLIENT, "rt-1", access_token="at-1", sign_in=UrllibGoogleSignIn())
    with (
        caplog.at_level(logging.DEBUG, logger="apps.finance.adapters"),
        pytest.raises(NoAnswer) as exc,
    ):
        box.address()
    assert exc.value.network is True
    assert "CANARY-PROXY-SECRET" not in str(exc.value)
    assert "CANARY-PROXY-SECRET" not in caplog.text


def test_real_adapters_never_leak_secrets_or_payee_in_logs_or_exceptions(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    canary_code = "CANARY-REAL-CODE-101"
    canary_verifier = "CANARY-REAL-VERIFIER-102"
    canary_state = "CANARY-REAL-STATE-103"
    canary_access = "CANARY-REAL-ACCESS-104"
    canary_refresh = "CANARY-REAL-REFRESH-105"
    canary_cid = "CANARY-REAL-CID-106"
    canary_csec = "CANARY-REAL-CSEC-107"
    canary_payee = "CANARY PAYEE REAL 108"
    canary_client = OAuthClient(canary_cid, canary_csec)

    raw_mail_bytes = mb_transfer_mail(payee=f"{canary_payee} - 0000111122")
    stage = {"mode": "fail_exchange"}

    def reply(method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if path == "/token":
            if stage["mode"] == "fail_exchange":
                return _json_reply(
                    400,
                    {
                        "error": "invalid_grant",
                        "error_description": f"bad {canary_code} {canary_verifier} {canary_csec}",
                    },
                )
            if stage["mode"] == "fail_refresh":
                return _json_reply(
                    401,
                    {
                        "error": "invalid_client",
                        "error_description": f"bad {canary_cid} {canary_csec} {canary_refresh}",
                    },
                )
            return _json_reply(
                200,
                {
                    "access_token": canary_access,
                    "refresh_token": canary_refresh,
                    "scope": GMAIL_READONLY_SCOPE,
                },
            )
        if stage["mode"] == "always_401":
            return _json_reply(
                401,
                {
                    "error": {
                        "code": 401,
                        "message": f"rejected {canary_access} {canary_state}",
                        "errors": [{"reason": f"custom-{canary_access}"}],
                    }
                },
            )
        return _json_reply(
            200,
            {
                "id": "m1",
                "internalDate": "1766622600000",
                "raw": _b64url(raw_mail_bytes),
            },
        )

    caught_texts: list[str] = []
    with (
        local_server(reply) as (base_url, _),
        caplog.at_level(logging.DEBUG),
    ):
        monkeypatch.setattr(adapters, "TOKEN_HOST", base_url)
        monkeypatch.setattr(adapters, "GMAIL_HOST", base_url)
        sign_in = UrllibGoogleSignIn()
        sign_in.address_for(
            canary_client,
            state=canary_state,
            challenge="challenge-1",
            redirect="http://127.0.0.1:8765/cb",
        )

        # 1. Failed exchange
        with pytest.raises(KeyRefused) as exc1:
            sign_in.exchange(
                canary_client,
                code=canary_code,
                verifier=canary_verifier,
                redirect="http://127.0.0.1:8765/cb",
            )
        caught_texts.append(f"{exc1.value!s} {exc1.value!r}")

        # 2. Failed refresh
        stage["mode"] = "fail_refresh"
        with pytest.raises(ClientGone) as exc2:
            sign_in.refresh(canary_client, canary_refresh)
        caught_texts.append(f"{exc2.value!s} {exc2.value!r}")

        # 3. 401 twice
        stage["mode"] = "always_401"
        box = GmailMailBox(
            canary_client, canary_refresh, access_token=canary_access, sign_in=sign_in
        )
        with pytest.raises(KeyRefused) as exc3:
            box.address()
        caught_texts.append(f"{exc3.value!s} {exc3.value!r}")

        # 4. Read a mail with a canary payee
        stage["mode"] = "ok"
        fetched = box.raw("m1")
        parsed = bank_mails.read_mail(fetched.data, minor_units=DEFAULT_MINOR_UNITS)
        assert parsed.payee_name == canary_payee

    blob = caplog.text + "\n" + "\n".join(caught_texts)
    for secret in (
        canary_code,
        canary_verifier,
        canary_state,
        canary_access,
        canary_refresh,
        canary_cid,
        canary_csec,
        canary_payee,
    ):
        assert secret not in blob
