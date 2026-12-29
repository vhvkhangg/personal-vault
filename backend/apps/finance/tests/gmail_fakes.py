"""In-memory fakes and offline guards for finance's Gmail adapters."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlencode

from apps.finance.adapters import (
    AUTH_HOST,
    GMAIL_READONLY_SCOPE,
    GmailKeyError,
    NotFound,
    OAuthClient,
    RawMail,
    StoredGmailKey,
    TokenAnswer,
)


class FakeGmailKeys:
    """In-memory `GmailKeys` fake; tests never touch Windows Credential Manager."""

    def __init__(self, initial: StoredGmailKey | None = None) -> None:
        self.stored: StoredGmailKey | None = initial
        self.error: Exception | None = None
        self.set_error: Exception | None = None
        self.set_calls: int = 0
        self.delete_calls: int = 0

    def get(self) -> StoredGmailKey | None:
        if self.error is not None:
            raise self.error
        return self.stored

    def set(self, entry: StoredGmailKey) -> None:
        if self.error is not None:
            raise self.error
        if self.set_error is not None:
            raise self.set_error
        self.set_calls += 1
        self.stored = entry

    def delete(self) -> None:
        if self.error is not None:
            raise self.error
        self.delete_calls += 1
        self.stored = None


class OfflineGoogleSignIn:
    """Guard installed by `backend/conftest.py` so no test talks to Google by mistake."""

    def address_for(self, client: OAuthClient, *, state: str, challenge: str, redirect: str) -> str:
        raise AssertionError("Gmail tests need a fake GoogleSignIn")

    def exchange(
        self, client: OAuthClient, *, code: str, verifier: str, redirect: str
    ) -> TokenAnswer:
        raise AssertionError("Gmail tests need a fake GoogleSignIn")

    def refresh(self, client: OAuthClient, token: str) -> str:
        raise AssertionError("Gmail tests need a fake GoogleSignIn")


class OfflineMailBox:
    """Guard installed by `backend/conftest.py` so no test talks to Gmail by mistake."""

    def address(self) -> str:
        raise AssertionError("Gmail tests need a fake MailBox")

    def ids_since(self, day: date) -> list[str]:
        raise AssertionError("Gmail tests need a fake MailBox")

    def newest(self, limit: int = 20) -> list[str]:
        raise AssertionError("Gmail tests need a fake MailBox")

    def raw(self, message_id: str) -> RawMail:
        raise AssertionError("Gmail tests need a fake MailBox")


def offline_mail_box(
    client: OAuthClient,
    refresh_token: str,
    *,
    access_token: str = "",
    sign_in: object | None = None,
) -> OfflineMailBox:
    del client, refresh_token, access_token, sign_in
    return OfflineMailBox()


@dataclass
class FakeGoogleSignIn:
    """Controllable `GoogleSignIn` fake recording every exchange and refresh call."""

    exchange_result: TokenAnswer | Exception = field(
        default_factory=lambda: TokenAnswer(
            access_token="fake-access-token",
            refresh_token="fake-refresh-token",
            scopes=frozenset({GMAIL_READONLY_SCOPE}),
        )
    )
    refresh_result: str | Exception = "fake-refreshed-access-token"
    exchange_calls: list[tuple[OAuthClient, str, str, str]] = field(default_factory=list)
    refresh_calls: list[tuple[OAuthClient, str]] = field(default_factory=list)
    on_call: Callable[[str], None] | None = None

    def address_for(self, client: OAuthClient, *, state: str, challenge: str, redirect: str) -> str:
        if self.on_call is not None:
            self.on_call("address_for")
        params = {
            "client_id": client.client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": GMAIL_READONLY_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"{AUTH_HOST}/o/oauth2/v2/auth?{urlencode(params)}"

    def exchange(
        self, client: OAuthClient, *, code: str, verifier: str, redirect: str
    ) -> TokenAnswer:
        if self.on_call is not None:
            self.on_call("exchange")
        self.exchange_calls.append((client, code, verifier, redirect))
        if isinstance(self.exchange_result, Exception):
            raise self.exchange_result
        return self.exchange_result

    def refresh(self, client: OAuthClient, token: str) -> str:
        if self.on_call is not None:
            self.on_call("refresh")
        self.refresh_calls.append((client, token))
        if isinstance(self.refresh_result, Exception):
            raise self.refresh_result
        return self.refresh_result


@dataclass
class FakeMailBox:
    """Controllable `MailBox` fake with per-message payloads or errors and call hooks."""

    email_address: str | Exception = "bank-test@gmail.example"
    mails: dict[str, RawMail | Exception] = field(default_factory=dict)
    ordered_ids: list[str] | None = None
    ids_since_error: Exception | None = None
    newest_error: Exception | None = None
    since_calls: list[date] = field(default_factory=list)
    newest_calls: list[int] = field(default_factory=list)
    raw_calls: list[str] = field(default_factory=list)
    address_calls: int = 0
    on_raw: Callable[[str], RawMail | Exception | None] | None = None
    on_call: Callable[[str], None] | None = None
    filter_by_day: bool = False

    def address(self) -> str:
        if self.on_call is not None:
            self.on_call("address")
        self.address_calls += 1
        if isinstance(self.email_address, Exception):
            raise self.email_address
        return self.email_address

    def _all_ids_oldest_first(self) -> list[str]:
        if self.ordered_ids is not None:
            return list(self.ordered_ids)
        return list(self.mails.keys())

    def ids_since(self, day: date) -> list[str]:
        if self.on_call is not None:
            self.on_call("ids_since")
        self.since_calls.append(day)
        if self.ids_since_error is not None:
            raise self.ids_since_error
        ids = self._all_ids_oldest_first()
        if not self.filter_by_day:
            return ids
        from datetime import datetime
        from zoneinfo import ZoneInfo

        cutoff = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
        kept: list[str] = []
        for mid in ids:
            item = self.mails.get(mid)
            if isinstance(item, RawMail):
                if item.sent_at >= cutoff:
                    kept.append(mid)
            else:
                kept.append(mid)
        return kept

    def newest(self, limit: int = 20) -> list[str]:
        if self.on_call is not None:
            self.on_call("newest")
        self.newest_calls.append(limit)
        if self.newest_error is not None:
            raise self.newest_error
        return list(reversed(self._all_ids_oldest_first()))[:limit]

    def raw(self, message_id: str) -> RawMail:
        if self.on_call is not None:
            self.on_call("raw")
        self.raw_calls.append(message_id)
        if self.on_raw is not None:
            hook_result = self.on_raw(message_id)
            if isinstance(hook_result, Exception):
                raise hook_result
            if hook_result is not None:
                return hook_result
        item = self.mails.get(message_id)
        if item is None:
            raise NotFound
        if isinstance(item, Exception):
            raise item
        return item


__all__ = [
    "FakeGmailKeys",
    "FakeGoogleSignIn",
    "FakeMailBox",
    "GmailKeyError",
    "OfflineGoogleSignIn",
    "OfflineMailBox",
    "offline_mail_box",
]
