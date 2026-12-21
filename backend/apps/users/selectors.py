"""Reads for `users`: the single account and the privacy mode of a request.

`get_account()` takes no privacy mode: these rows are machine-local and hold no vault
data (docs/modules/users.md → Slice 2, carried over from slice 1).
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta

from apps.users.models import User
from shared.privacy import PrivacyMode

UNLOCKED_AT_KEY = "privacy_unlocked_at"
LAST_ACTION_KEY = "privacy_last_action"
PROCESS_KEY = "privacy_process"
IDLE_TIMEOUT = timedelta(minutes=10)
# PRIVATE never survives an app restart, even if the system clock moves back.
PROCESS_ID = secrets.token_hex(16)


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


def privacy_mode(session: Mapping[str, object], *, now: datetime) -> PrivacyMode:
    """Decide PUBLIC or PRIVATE from the session. Anything unexpected gives PUBLIC."""
    process = session.get(PROCESS_KEY)
    if (
        not isinstance(process, str)
        or not process.isascii()
        or not secrets.compare_digest(process, PROCESS_ID)
    ):
        return PrivacyMode.PUBLIC
    unlocked_at = _read_time(session, UNLOCKED_AT_KEY)
    last_action = _read_time(session, LAST_ACTION_KEY)
    if unlocked_at is None or last_action is None:
        return PrivacyMode.PUBLIC
    if not unlocked_at <= last_action <= now:
        return PrivacyMode.PUBLIC
    if now - last_action >= IDLE_TIMEOUT:
        return PrivacyMode.PUBLIC
    return PrivacyMode.PRIVATE
