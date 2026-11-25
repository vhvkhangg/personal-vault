"""Reads for `users`: the single account and the privacy mode of a request.

`get_account()` takes no privacy mode: these rows are machine-local and hold no vault
data (docs/modules/users.md → Slice 2, carried over from slice 1).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from django.http import HttpRequest

from apps.users.models import User
from shared.clock import SystemClock
from shared.privacy import PrivacyMode

UNLOCKED_AT_KEY = "privacy_unlocked_at"
LAST_ACTION_KEY = "privacy_last_action"
IDLE_TIMEOUT = timedelta(minutes=10)
# PRIVATE never survives an app restart: an unlock older than this process is ignored.
PROCESS_STARTED_AT = SystemClock().now()
# Attribute the middleware sets on each request.
REQUEST_MODE_ATTR = "privacy_mode"


def get_account() -> User | None:
    """Return the vault's single account, or None before it is created."""
    return User.objects.first()


def account_has_pin() -> bool:
    account = get_account()
    return account is not None and bool(account.pin_hash)


def _read_time(session: Mapping[str, object], key: str) -> datetime | None:
    value = session.get(key)
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def privacy_mode(
    session: Mapping[str, object], *, now: datetime, started_at: datetime | None = None
) -> PrivacyMode:
    """Decide PUBLIC or PRIVATE from the session. Anything unexpected gives PUBLIC."""
    started = started_at if started_at is not None else PROCESS_STARTED_AT
    unlocked_at = _read_time(session, UNLOCKED_AT_KEY)
    last_action = _read_time(session, LAST_ACTION_KEY)
    if unlocked_at is None or last_action is None:
        return PrivacyMode.PUBLIC
    if not started < unlocked_at <= last_action <= now:
        return PrivacyMode.PUBLIC
    if now - last_action >= IDLE_TIMEOUT:
        return PrivacyMode.PUBLIC
    return PrivacyMode.PRIVATE


def request_mode(request: HttpRequest) -> PrivacyMode:
    """The mode the middleware decided for this request; PUBLIC if it did not run."""
    mode = getattr(request, REQUEST_MODE_ATTR, None)
    return mode if isinstance(mode, PrivacyMode) else PrivacyMode.PUBLIC
