"""External payload shapes and Gmail adapters for finance (Pattern: Adapter)."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from http.client import HTTPException
from ipaddress import ip_address
from typing import Protocol, override
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

import keyring
import keyring.errors
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from apps.vault.selectors import VaultError

logger = logging.getLogger(__name__)

# Fixed HTTPS hosts as module constants (never a setting; tests replace with a local server).
AUTH_HOST = "https://accounts.google.com"
TOKEN_HOST = "https://oauth2.googleapis.com"  # noqa: S105 - OAuth2 endpoint host, not a secret
GMAIL_HOST = "https://gmail.googleapis.com"

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
BANK_SENDERS: tuple[str, ...] = (
    "mbebanking@mbbank.com.vn",
    "mbcard@mbbank.com.vn",
    "no-reply@momo.vn",
)
_SENDERS_QUERY = "{" + " ".join(f"from:{addr}" for addr in BANK_SENDERS) + "}"

GMAIL_KEY_SERVICE_SUFFIX = "-gmail"
GMAIL_KEY_ENTRY = "gmail"
MAX_CREDENTIAL_UTF16_BYTES = 2560
MAX_RAW_MAIL_BYTES = 25 * 1024 * 1024
MAX_JSON_BYTES = 4 * 1024 * 1024
_MAX_ERROR_BYTES = 64 * 1024
_MAX_LIST_PAGES = 200
_LIST_PAGE_SIZE = 500
TIMEOUT = 20
USER_AGENT = "PersonalVault/1.0"

_VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")

_CLIENT_GONE_REASONS = frozenset({"invalid_client", "deleted_client", "unauthorized_client"})
_KEY_REFUSED_API_REASONS = frozenset({"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"})
_API_OFF_REASONS = frozenset({"accessNotConfigured", "SERVICE_DISABLED"})
_LOGGABLE_REASONS = frozenset(
    {
        "invalid_grant",
        "invalid_client",
        "deleted_client",
        "unauthorized_client",
        "invalid_request",
        "access_denied",
        "insufficientPermissions",
        "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
        "accessNotConfigured",
        "SERVICE_DISABLED",
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "dailyLimitExceeded",
        "quotaExceeded",
        "RATE_LIMIT_EXCEEDED",
        "notFound",
        "backendError",
        "internalError",
        "authError",
    }
)


@dataclass(frozen=True, slots=True)
class RawMail:
    """One raw RFC 5322 mail message fetched from a mailbox."""

    message_id: str
    sent_at: datetime
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class OAuthClient:
    """Desktop-app OAuth client values supplied by the owner's Google JSON file."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class StoredGmailKey:
    """One Windows Credential Manager entry holding client values, refresh token and address."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    refresh_token: str = field(default="", repr=False)
    address: str = field(default="", repr=False)

    @property
    def client(self) -> OAuthClient:
        return OAuthClient(client_id=self.client_id, client_secret=self.client_secret)

    @property
    def is_connected(self) -> bool:
        return bool(self.refresh_token)


@dataclass(frozen=True, slots=True)
class TokenAnswer:
    """Tokens and granted scopes returned by Google's OAuth token endpoint."""

    access_token: str = field(repr=False)
    refresh_token: str = field(default="", repr=False)
    scopes: frozenset[str] = frozenset()


class GmailError(VaultError):
    """Base error for Gmail credentials, OAuth and API calls."""

    public_message = "Không kết nối được với Gmail. App tự thử lại sau 15 phút."


class GmailKeyError(GmailError):
    """Windows Credential Manager refused or the entry exceeded the 2,560-byte UTF-16 limit."""

    public_message = (
        "Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại."
    )


class KeyRefused(GmailError):
    public_message = "Gmail cần kết nối lại nên chưa đọc được thư mới."


class ClientGone(GmailError):
    public_message = "File chìa khóa này không còn dùng được: làm lại từ bước 1."


class ApiOff(GmailError):
    public_message = "Chưa bật Gmail API: làm lại bước 3, đợi vài phút rồi bấm “Đọc thư ngay”."


class NotFound(GmailError):
    public_message = "Không tìm thấy thư này trong Gmail."


class NoAnswer(GmailError):
    public_message = "Không kết nối được với Gmail. App tự thử lại sau 15 phút."

    def __init__(self, *, network: bool = False) -> None:
        self.network = network
        super().__init__(self.public_message)


class _ResponseTooLarge(Exception):
    """Internal marker when a response exceeds its byte cap."""


class GmailKeys(Protocol):
    def get(self) -> StoredGmailKey | None: ...
    def set(self, entry: StoredGmailKey) -> None: ...
    def delete(self) -> None: ...


class GoogleSignIn(Protocol):
    def address_for(
        self, client: OAuthClient, *, state: str, challenge: str, redirect: str
    ) -> str: ...
    def exchange(
        self, client: OAuthClient, *, code: str, verifier: str, redirect: str
    ) -> TokenAnswer: ...
    def refresh(self, client: OAuthClient, token: str) -> str: ...


class MailBox(Protocol):
    def address(self) -> str: ...
    def ids_since(self, day: date) -> list[str]: ...
    def newest(self, limit: int = 20) -> list[str]: ...
    def raw(self, message_id: str) -> RawMail: ...


def _key_service() -> str:
    return f"{settings.SYNC_KEY_SERVICE}{GMAIL_KEY_SERVICE_SUFFIX}"


class CredentialManagerGmailKeys:
    """Gmail OAuth credentials in Windows Credential Manager, never in the database."""

    @sensitive_variables()
    def get(self) -> StoredGmailKey | None:
        try:
            raw: str | None = keyring.get_password(_key_service(), GMAIL_KEY_ENTRY)
        except Exception:
            # Each keyring backend raises its own error type (e.g. pywintypes.error on Windows).
            raise GmailKeyError from None
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            raise GmailKeyError from None
        if not isinstance(data, dict):
            raise GmailKeyError
        client_id = data.get("client_id")
        client_secret = data.get("client_secret")
        refresh_token = data.get("refresh_token", "")
        address = data.get("address", "")
        if not (
            isinstance(client_id, str)
            and client_id
            and isinstance(client_secret, str)
            and client_secret
            and isinstance(refresh_token, str)
            and isinstance(address, str)
        ):
            raise GmailKeyError
        return StoredGmailKey(
            client_id=client_id,
            client_secret=client_secret,
            refresh_token=refresh_token,
            address=address,
        )

    @sensitive_variables()
    def set(self, entry: StoredGmailKey) -> None:
        payload = json.dumps(
            {
                "client_id": entry.client_id,
                "client_secret": entry.client_secret,
                "refresh_token": entry.refresh_token,
                "address": entry.address,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        )
        if len(payload.encode("utf-16-le")) > MAX_CREDENTIAL_UTF16_BYTES:
            raise GmailKeyError
        service = _key_service()
        # Write twice: keyring's WinVaultKeyring copies the entry it replaces to
        # `<user>@<service>`, so the second write puts the new payload over that copy too
        # without ever leaving a moment without a key.
        try:
            keyring.set_password(service, GMAIL_KEY_ENTRY, payload)
            keyring.set_password(service, GMAIL_KEY_ENTRY, payload)
        except Exception:
            raise GmailKeyError from None

    @sensitive_variables()
    def delete(self) -> None:
        try:
            keyring.delete_password(_key_service(), GMAIL_KEY_ENTRY)
        except keyring.errors.PasswordDeleteError:
            return
        except Exception:
            raise GmailKeyError from None


class _NoRedirect(HTTPRedirectHandler):
    @override
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        return None


def _checked_url(host: str, path: str, query: Mapping[str, str] | None = None) -> str:
    parsed = urlsplit(host)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise NoAnswer
    hostname = parsed.hostname or ""
    if parsed.scheme == "https":
        if not hostname:
            raise NoAnswer
    elif parsed.scheme == "http":
        try:
            is_local = ip_address(hostname).is_loopback
        except ValueError:
            is_local = False
        if not is_local:
            raise NoAnswer
    else:
        raise NoAnswer
    base = host.rstrip("/") + path
    return f"{base}?{urlencode(query)}" if query else base


def _log_error(kind: str, *, status: int, reason: str = "") -> None:
    safe_reason = reason if reason in _LOGGABLE_REASONS else ""
    if safe_reason:
        logger.warning("gmail %s: status=%d reason=%s", kind, status, safe_reason)
    else:
        logger.warning("gmail %s: status=%d", kind, status)


def _extract_reasons(body: bytes) -> list[str]:
    try:
        data = json.loads(body)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    reasons: list[str] = []
    err = data.get("error")
    if isinstance(err, str):
        reasons.append(err)
    elif isinstance(err, dict):
        for key in ("errors", "details"):
            items = err.get(key)
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("reason"), str):
                        reasons.append(item["reason"])
    return reasons


def _first_loggable(reasons: list[str]) -> str:
    for reason in reasons:
        if reason in _LOGGABLE_REASONS:
            return reason
    return ""


def _classify_oauth_error(status: int, body: bytes) -> GmailError:
    reasons = _extract_reasons(body)
    for reason in reasons:
        if reason in _CLIENT_GONE_REASONS:
            _log_error("ClientGone", status=status, reason=reason)
            return ClientGone()
    if "invalid_grant" in reasons:
        _log_error("KeyRefused", status=status, reason="invalid_grant")
        return KeyRefused()
    _log_error("NoAnswer", status=status, reason=_first_loggable(reasons))
    return NoAnswer()


def _classify_api_error(status: int, body: bytes, *, not_found_ok: bool) -> GmailError:
    reasons = _extract_reasons(body)
    if status == 403:
        for reason in reasons:
            if reason in _KEY_REFUSED_API_REASONS:
                _log_error("KeyRefused", status=status, reason=reason)
                return KeyRefused()
        for reason in reasons:
            if reason in _API_OFF_REASONS:
                _log_error("ApiOff", status=status, reason=reason)
                return ApiOff()
    if status == 404 and not_found_ok:
        _log_error("NotFound", status=status, reason=_first_loggable(reasons))
        return NotFound()
    _log_error("NoAnswer", status=status, reason=_first_loggable(reasons))
    return NoAnswer()


@sensitive_variables()
def _send_http(
    url: str,
    *,
    method: str,
    headers: Mapping[str, str],
    body: bytes | None,
    max_bytes: int,
) -> tuple[int, bytes]:
    """Perform one HTTP request without redirects; returns `(status, body)` or raises on network
    or size-cap overflow. HTTP error statuses return `(error.code, error_body)`."""
    request = Request(  # noqa: S310 - scheme and host validated in `_checked_url`
        url,
        data=body,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json", **headers},
        method=method,
    )
    opener = build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            content_length = response.headers.get("Content-Length")
            if content_length is not None:
                try:
                    if int(content_length) > max_bytes:
                        raise _ResponseTooLarge
                except ValueError:
                    pass
            payload: bytes = response.read(max_bytes + 1)
            if len(payload) > max_bytes:
                raise _ResponseTooLarge
            return int(response.status), payload
    except HTTPError as error:
        with error:
            try:
                error_body = error.read(_MAX_ERROR_BYTES)
            except OSError, HTTPException:
                error_body = b""
        return int(error.code), error_body
    except URLError, OSError, TimeoutError, HTTPException, ValueError:
        _log_error("NoAnswer", status=0)
        raise NoAnswer(network=True) from None


def _parse_json_object(data: bytes) -> dict[str, object]:
    try:
        parsed = json.loads(data)
    except ValueError:
        _log_error("NoAnswer", status=200)
        raise NoAnswer from None
    if not isinstance(parsed, dict):
        _log_error("NoAnswer", status=200)
        raise NoAnswer
    return parsed


def _parse_internal_date(value: object) -> datetime:
    if not isinstance(value, str) or not value or not value.isascii() or not value.isdigit():
        _log_error("NoAnswer", status=200)
        raise NoAnswer
    try:
        return _EPOCH + timedelta(milliseconds=int(value))
    except OverflowError, ValueError:
        _log_error("NoAnswer", status=200)
        raise NoAnswer from None


def _decode_base64url(value: object) -> bytes:
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or _BASE64URL_RE.fullmatch(value) is None
    ):
        _log_error("NoAnswer", status=200)
        raise NoAnswer
    if "=" in value:
        if len(value) % 4 != 0:
            _log_error("NoAnswer", status=200)
            raise NoAnswer
        padded = value
    else:
        if len(value) % 4 == 1:
            _log_error("NoAnswer", status=200)
            raise NoAnswer
        padded = value + ("=" * (-len(value) % 4))
    try:
        return base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except ValueError, binascii.Error:
        _log_error("NoAnswer", status=200)
        raise NoAnswer from None


def _valid_message_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 64
        or not value.isascii()
        or not value.isalnum()
    ):
        _log_error("NoAnswer", status=200)
        raise NoAnswer
    return value


def _is_printable_ascii(text: str) -> bool:
    return all(0x21 <= ord(ch) <= 0x7E for ch in text)


class UrllibGoogleSignIn:
    """Google OAuth2 desktop-app endpoints over standard-library `urllib`."""

    @sensitive_variables()
    def address_for(self, client: OAuthClient, *, state: str, challenge: str, redirect: str) -> str:
        return _checked_url(
            AUTH_HOST,
            "/o/oauth2/v2/auth",
            {
                "client_id": client.client_id,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": GMAIL_READONLY_SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )

    @sensitive_variables()
    def _post_token(self, form: Mapping[str, str]) -> dict[str, object]:
        url = _checked_url(TOKEN_HOST, "/token")
        body = urlencode(form).encode("utf-8")
        try:
            status, payload = _send_http(
                url,
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                body=body,
                max_bytes=MAX_JSON_BYTES,
            )
        except _ResponseTooLarge:
            _log_error("NoAnswer", status=200)
            raise NoAnswer from None
        if status != 200:
            raise _classify_oauth_error(status, payload)
        return _parse_json_object(payload)

    @sensitive_variables()
    def exchange(
        self, client: OAuthClient, *, code: str, verifier: str, redirect: str
    ) -> TokenAnswer:
        data = self._post_token(
            {
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": redirect,
                "grant_type": "authorization_code",
            }
        )
        access_token = data.get("access_token")
        refresh_token = data.get("refresh_token", "")
        raw_scope = data.get("scope", "")
        if (
            not isinstance(access_token, str)
            or not access_token
            or not _is_printable_ascii(access_token)
            or not isinstance(refresh_token, str)
            or (refresh_token and not _is_printable_ascii(refresh_token))
            or not isinstance(raw_scope, str)
        ):
            _log_error("NoAnswer", status=200)
            raise NoAnswer
        return TokenAnswer(
            access_token=access_token,
            refresh_token=refresh_token,
            scopes=frozenset(raw_scope.split()),
        )

    @sensitive_variables()
    def refresh(self, client: OAuthClient, token: str) -> str:
        data = self._post_token(
            {
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "refresh_token": token,
                "grant_type": "refresh_token",
            }
        )
        access_token = data.get("access_token")
        if (
            not isinstance(access_token, str)
            or not access_token
            or not _is_printable_ascii(access_token)
        ):
            _log_error("NoAnswer", status=200)
            raise NoAnswer
        return access_token


class GmailMailBox:
    """Gmail REST API reader over `urllib`; keeps the access token only in memory."""

    def __init__(
        self,
        client: OAuthClient,
        refresh_token: str,
        *,
        access_token: str = "",
        sign_in: GoogleSignIn | None = None,
    ) -> None:
        self._client = client
        self._refresh_token = refresh_token
        self._access_token = access_token
        self._sign_in = google_sign_in() if sign_in is None else sign_in

    @sensitive_variables()
    def _get_json(
        self,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        not_found_ok: bool = False,
    ) -> dict[str, object]:
        url = _checked_url(GMAIL_HOST, path, query)
        refreshed = False
        if not self._access_token:
            self._access_token = self._sign_in.refresh(self._client, self._refresh_token)
            refreshed = True
        while True:
            status, payload = _send_http(
                url,
                method="GET",
                headers={"Authorization": f"Bearer {self._access_token}"},
                body=None,
                max_bytes=max_bytes,
            )
            if status == 401:
                if refreshed:
                    self._access_token = ""
                    _log_error("KeyRefused", status=401)
                    raise KeyRefused
                self._access_token = self._sign_in.refresh(self._client, self._refresh_token)
                refreshed = True
                continue
            if status != 200:
                raise _classify_api_error(status, payload, not_found_ok=not_found_ok)
            return _parse_json_object(payload)

    @sensitive_variables()
    def address(self) -> str:
        try:
            data = self._get_json("/gmail/v1/users/me/profile", query={"fields": "emailAddress"})
        except _ResponseTooLarge:
            _log_error("NoAnswer", status=200)
            raise NoAnswer from None
        email_address = data.get("emailAddress")
        if not isinstance(email_address, str) or not email_address.strip():
            _log_error("NoAnswer", status=200)
            raise NoAnswer
        return email_address.strip().lower()

    @sensitive_variables()
    def _list_page(
        self, *, q: str, max_results: int, page_token: str = ""
    ) -> tuple[list[str], str]:
        query: dict[str, str] = {
            "q": q,
            "includeSpamTrash": "true",
            "maxResults": str(max_results),
            "fields": "messages/id,nextPageToken",
        }
        if page_token:
            query["pageToken"] = page_token
        try:
            data = self._get_json("/gmail/v1/users/me/messages", query=query)
        except _ResponseTooLarge:
            _log_error("NoAnswer", status=200)
            raise NoAnswer from None
        raw_messages = data.get("messages")
        ids: list[str] = []
        if raw_messages is not None:
            if not isinstance(raw_messages, list):
                _log_error("NoAnswer", status=200)
                raise NoAnswer
            for item in raw_messages:
                if not isinstance(item, dict):
                    _log_error("NoAnswer", status=200)
                    raise NoAnswer
                ids.append(_valid_message_id(item.get("id")))
        next_token = data.get("nextPageToken", "")
        if not isinstance(next_token, str):
            _log_error("NoAnswer", status=200)
            raise NoAnswer
        return ids, next_token

    @sensitive_variables()
    def ids_since(self, day: date) -> list[str]:
        start_epoch = int(datetime(day.year, day.month, day.day, tzinfo=_VIETNAM_TZ).timestamp())
        q = f"{_SENDERS_QUERY} after:{start_epoch}"
        collected: list[str] = []
        seen_tokens: set[str] = set()
        page_token = ""
        for _ in range(_MAX_LIST_PAGES):
            page_ids, next_token = self._list_page(
                q=q, max_results=_LIST_PAGE_SIZE, page_token=page_token
            )
            collected.extend(page_ids)
            if not next_token:
                return list(dict.fromkeys(reversed(collected)))
            if next_token in seen_tokens:
                _log_error("NoAnswer", status=200)
                raise NoAnswer
            seen_tokens.add(next_token)
            page_token = next_token
        _log_error("NoAnswer", status=200)
        raise NoAnswer

    @sensitive_variables()
    def newest(self, limit: int = 20) -> list[str]:
        page_ids, _ = self._list_page(q=_SENDERS_QUERY, max_results=limit)
        return page_ids[:limit]

    @sensitive_variables()
    def raw(self, message_id: str) -> RawMail:
        checked_id = _valid_message_id(message_id)
        path = f"/gmail/v1/users/me/messages/{checked_id}"
        try:
            data = self._get_json(
                path,
                query={"format": "raw"},
                max_bytes=MAX_RAW_MAIL_BYTES,
                not_found_ok=True,
            )
        except _ResponseTooLarge:
            try:
                minimal = self._get_json(
                    path,
                    query={"format": "minimal", "fields": "internalDate"},
                    max_bytes=MAX_JSON_BYTES,
                    not_found_ok=True,
                )
            except _ResponseTooLarge:
                _log_error("NoAnswer", status=200)
                raise NoAnswer from None
            sent_at = _parse_internal_date(minimal.get("internalDate"))
            return RawMail(message_id=checked_id, sent_at=sent_at, data=b"")
        sent_at = _parse_internal_date(data.get("internalDate"))
        raw_bytes = _decode_base64url(data.get("raw"))
        return RawMail(message_id=checked_id, sent_at=sent_at, data=raw_bytes)


def gmail_keys() -> GmailKeys:
    return CredentialManagerGmailKeys()


def google_sign_in() -> GoogleSignIn:
    return UrllibGoogleSignIn()


def mail_box(
    client: OAuthClient,
    refresh_token: str,
    *,
    access_token: str = "",
    sign_in: GoogleSignIn | None = None,
) -> MailBox:
    return GmailMailBox(
        client,
        refresh_token,
        access_token=access_token,
        sign_in=sign_in,
    )
