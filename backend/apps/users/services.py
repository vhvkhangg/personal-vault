"""Login limit for the single account (docs/modules/users.md → Slice 1).

Five failed attempts in a row lock login for 15 minutes. With one account there is
nothing else to count against, so the state lives on the account row and every failed
attempt counts, whatever username was typed.

The password check is slow (Argon2), so several attempts can be in flight at once. The
record functions therefore re-check the lock inside their transaction (SQLite runs it
with IMMEDIATE, i.e. holding the write lock): an attempt that started before the lock
can neither log in nor restart the count.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.db import transaction

from apps.users.models import User
from apps.users.selectors import get_account

MAX_FAILED_LOGINS = 5
LOCK_DURATION = timedelta(minutes=15)

logger = logging.getLogger("users.login")


class LoginLocked(Exception):  # noqa: N818 - reads as a state, like Django's PermissionDenied
    """Login is locked after too many failed attempts."""


def _is_locked(account: User, now: datetime) -> bool:
    return account.locked_until is not None and account.locked_until > now


def check_not_locked(*, now: datetime) -> None:
    account = get_account()
    if account is not None and _is_locked(account, now):
        raise LoginLocked


@transaction.atomic
def record_failed_login(*, now: datetime) -> None:
    account = get_account()
    if account is None or _is_locked(account, now):
        return
    failures = account.failed_logins + 1
    if failures >= MAX_FAILED_LOGINS:
        User.objects.filter(pk=account.pk).update(failed_logins=0, locked_until=now + LOCK_DURATION)
        logger.warning("login locked for %s (account %s)", LOCK_DURATION, account.pk)
    else:
        User.objects.filter(pk=account.pk).update(failed_logins=failures, locked_until=None)
        logger.info("login failed (account %s)", account.pk)


@transaction.atomic
def record_successful_login(*, now: datetime) -> None:
    """Reset the count, or raise `LoginLocked` if a parallel attempt locked login."""
    account = get_account()
    if account is None:
        return
    if _is_locked(account, now):
        raise LoginLocked
    User.objects.filter(pk=account.pk).update(failed_logins=0, locked_until=None)
    logger.info("login ok (account %s)", account.pk)
