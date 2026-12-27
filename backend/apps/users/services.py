"""Use cases of `users` (docs/modules/users.md): login limit, PIN, privacy mode.

One attempt limiter serves both the password and the PIN: five failures in a row lock
that secret for 15 minutes. The state lives on the single account row.

The checks are slow (Argon2), so several attempts can be in flight at once. Recording a
result re-checks the lock inside a transaction (SQLite runs it with IMMEDIATE, i.e.
holding the write lock): an attempt that started before the lock landed can neither
succeed nor restart the count.
"""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from urllib.parse import urlencode

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.sessions.backends.base import SessionBase
from django.db import transaction
from django.urls import reverse
from django.views.decorators.debug import sensitive_variables

from apps.users import selectors
from apps.users.models import User
from apps.users.selectors import LAST_ACTION_KEY, PROCESS_KEY, UNLOCKED_AT_KEY, get_account
from shared.clock import Clock, SystemClock
from shared.privacy import PrivacyMode

# The one clock for login, PIN and privacy mode; tests replace it with a fake.
clock: Clock = SystemClock()

MAX_FAILED_LOGINS = 5
LOCK_DURATION = timedelta(minutes=15)
MAX_FAILED_PINS = 5
PIN_LOCK_DURATION = timedelta(minutes=15)
PIN_LENGTH = 6

login_logger = logging.getLogger("users.login")
privacy_logger = logging.getLogger("users.privacy")

Session = MutableMapping[str, object]


class LoginLocked(Exception):
    """Login is locked after too many failed attempts."""


class WrongPassword(Exception):
    """The account password was wrong, or login is locked (indistinguishable on purpose)."""


class InvalidPin(ValueError):
    """The new PIN is not 6 digits, or is too easy to guess."""


class PinNotSet(Exception):
    """No PIN has been set yet."""


class PinChangeNeedsPrivate(Exception):
    """An existing PIN can only be changed in PRIVATE mode."""


# Wrong and locked PINs share one message across the form and API.
PIN_REJECTED_MESSAGE = "PIN không đúng."


class PinRejected(Exception):
    """Wrong PIN, or PIN locked (indistinguishable on purpose)."""


# --- one attempt limiter for password and PIN ---------------------------------------


@dataclass(frozen=True)
class AttemptLimit:
    count_field: str
    until_field: str
    max_failures: int
    lock_for: timedelta
    logger: logging.Logger
    label: str


LOGIN_LIMIT = AttemptLimit(
    "failed_logins", "locked_until", MAX_FAILED_LOGINS, LOCK_DURATION, login_logger, "login"
)
PIN_LIMIT = AttemptLimit(
    "failed_pins", "pin_locked_until", MAX_FAILED_PINS, PIN_LOCK_DURATION, privacy_logger, "pin"
)


class _Locked(Exception):
    pass


def _is_locked(account: User, limit: AttemptLimit, now: datetime) -> bool:
    until = getattr(account, limit.until_field)
    return until is not None and until > now


@transaction.atomic
def _record_failure(limit: AttemptLimit, now: datetime) -> None:
    account = get_account()
    if account is None or _is_locked(account, limit, now):
        return
    failures = getattr(account, limit.count_field) + 1
    if failures >= limit.max_failures:
        changes = {limit.count_field: 0, limit.until_field: now + limit.lock_for}
        User.objects.filter(pk=account.pk).update(**changes)
        limit.logger.warning(
            "%s locked for %s (account %s)", limit.label, limit.lock_for, account.pk
        )
    else:
        User.objects.filter(pk=account.pk).update(**{limit.count_field: failures})
        limit.logger.info("%s failed (account %s)", limit.label, account.pk)


@transaction.atomic
def _record_success(limit: AttemptLimit, now: datetime) -> None:
    account = get_account()
    if account is None:
        return
    if _is_locked(account, limit, now):
        raise _Locked
    User.objects.filter(pk=account.pk).update(**{limit.count_field: 0, limit.until_field: None})
    limit.logger.info("%s ok (account %s)", limit.label, account.pk)


# --- login -------------------------------------------------------------------------


def check_not_locked(*, now: datetime) -> None:
    account = get_account()
    if account is not None and _is_locked(account, LOGIN_LIMIT, now):
        raise LoginLocked


def record_failed_login(*, now: datetime) -> None:
    _record_failure(LOGIN_LIMIT, now)


def record_successful_login(*, now: datetime) -> None:
    """Reset the count, or raise `LoginLocked` if a parallel attempt locked login."""
    try:
        _record_success(LOGIN_LIMIT, now)
    except _Locked:
        raise LoginLocked from None


@sensitive_variables("password")
def check_account_password(account: User, password: str, *, now: datetime) -> None:
    """The password asked again on a logged-in page (changing the PIN or the password).
    It counts in the login limit, so no page can be used to guess it; `WrongPassword` for
    a wrong one and while login is locked."""
    try:
        check_not_locked(now=now)
        if not account.check_password(password):
            record_failed_login(now=now)
            raise WrongPassword
        record_successful_login(now=now)
    except LoginLocked:
        raise WrongPassword from None


# --- PIN ---------------------------------------------------------------------------


def _validate_pin(pin: str) -> None:
    if len(pin) != PIN_LENGTH or any(char not in "0123456789" for char in pin):
        raise InvalidPin
    steps = {b - a for a, b in pairwise(int(char) for char in pin)}
    if steps in ({0}, {1}, {-1}):  # 777777, 123456, 654321
        raise InvalidPin


def set_pin(*, password: str, new_pin: str, now: datetime, mode: PrivacyMode) -> None:
    """Set the first PIN (password only), or change it (PRIVATE mode and password).

    Changing needs PRIVATE mode, i.e. the current PIN: otherwise anyone at a logged-in
    screen who knows (or whose browser fills in) the password could replace the PIN.
    The password check uses the login limit, so this cannot be used to guess it.
    A forgotten PIN is cleared by the owner with `manage.py reset_pin` (README).
    """
    _validate_pin(new_pin)
    account = get_account()
    if account is None:
        raise WrongPassword
    if account.pin_hash and mode is not PrivacyMode.PRIVATE:
        raise PinChangeNeedsPrivate
    check_account_password(account, password, now=now)
    # Only if the PIN is still the one checked above: a first PIN set by a parallel
    # request in the meantime must not be replaced from PUBLIC mode.
    changed = User.objects.filter(pk=account.pk, pin_hash=account.pin_hash).update(
        pin_hash=make_password(new_pin), failed_pins=0, pin_locked_until=None
    )
    if not changed:
        raise PinChangeNeedsPrivate
    privacy_logger.info("pin set (account %s)", account.pk)


def reset_pin() -> bool:
    """Forget the PIN (owner, from a terminal). Returns False if there was none."""
    account = get_account()
    if account is None or not account.pin_hash:
        return False
    User.objects.filter(pk=account.pk).update(pin_hash="", failed_pins=0, pin_locked_until=None)
    privacy_logger.warning("pin reset from the command line (account %s)", account.pk)
    return True


# --- privacy mode ------------------------------------------------------------------


def unlock(session: Session, *, pin: str, now: datetime) -> None:
    """Switch the session to PRIVATE if the PIN is right and not locked."""
    account = get_account()
    if account is None or not account.pin_hash:
        raise PinNotSet
    # Hash first, lock second: a locked PIN must take as long as a wrong one.
    pin_matches = check_password(pin, account.pin_hash)
    if _is_locked(account, PIN_LIMIT, now):
        raise PinRejected
    if not pin_matches:
        _record_failure(PIN_LIMIT, now)
        raise PinRejected
    try:
        _record_success(PIN_LIMIT, now)
    except _Locked:
        raise PinRejected from None
    session[UNLOCKED_AT_KEY] = now.isoformat()
    session[LAST_ACTION_KEY] = now.isoformat()
    session[PROCESS_KEY] = selectors.PROCESS_ID
    privacy_logger.info("privacy unlocked (account %s)", account.pk)


def touch(session: Session, *, now: datetime) -> None:
    """Record a user action, which keeps PRIVATE open for another 10 minutes; never moves
    the recorded time back."""
    current = selectors.last_action(session)
    if current is not None and now <= current:
        return
    session[LAST_ACTION_KEY] = now.isoformat()


def is_still_private(session: SessionBase, *, now: datetime) -> bool:
    """Whether the session as it is stored now, not as this request loaded it, is PRIVATE. The
    click that this request answers counts too, though it is not stored yet.

    When it is not, this request must not save its old copy: after the lock button or a logout
    that row is gone, and Django would answer 400 instead of the PIN page.
    """
    stored = type(session)(session.session_key)
    current = selectors.with_own_action(stored, session)
    if selectors.privacy_mode(current, now=now) is PrivacyMode.PRIVATE:
        return True
    session.modified = False
    return False


def pin_page_address(back_to: str = "") -> str:
    """The address of the PIN page, which leads on to `back_to` (without it, to the admin home)."""
    address = reverse("privacy-unlock")
    return f"{address}?{urlencode({'next': back_to})}" if back_to else address


def lock(session: Session) -> None:
    """Back to PUBLIC: on login and when PRIVATE has expired."""
    removed = session.pop(UNLOCKED_AT_KEY, None)
    session.pop(LAST_ACTION_KEY, None)
    session.pop(PROCESS_KEY, None)
    if removed is not None:
        privacy_logger.info("privacy locked")


def lock_now(session: SessionBase) -> None:
    """The lock button: back to PUBLIC, and give the session a new key.

    Django saves the whole session at the end of each request, so a request still in
    flight (another tab) could write the unlocked keys back. With a new key the old
    session row is gone, and that late save fails instead of reopening PRIVATE.
    """
    lock(session)
    session.cycle_key()
