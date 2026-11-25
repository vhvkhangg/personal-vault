"""Login limit for the single account (docs/modules/users.md → Slice 1).

Five failed attempts in a row lock login for 15 minutes. With one account there is
nothing else to count against, so the state lives on the account row and every failed
attempt counts, whatever username was typed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import F

from apps.users.models import User
from apps.users.selectors import get_account

MAX_FAILED_LOGINS = 5
LOCK_DURATION = timedelta(minutes=15)

logger = logging.getLogger("users.login")


class LoginLocked(Exception):  # noqa: N818 - reads as a state, like Django's PermissionDenied
    """Login is locked after too many failed attempts."""


def check_not_locked(*, now: datetime) -> None:
    account = get_account()
    if account is not None and account.locked_until is not None and account.locked_until > now:
        raise LoginLocked


@transaction.atomic
def record_failed_login(*, now: datetime) -> None:
    account = get_account()
    if account is None:
        return
    User.objects.filter(pk=account.pk).update(failed_logins=F("failed_logins") + 1)
    account.refresh_from_db(fields=["failed_logins"])
    if account.failed_logins >= MAX_FAILED_LOGINS:
        User.objects.filter(pk=account.pk).update(failed_logins=0, locked_until=now + LOCK_DURATION)
        logger.warning("login locked for %s (account %s)", LOCK_DURATION, account.pk)
    else:
        logger.info("login failed (account %s)", account.pk)


def record_successful_login() -> None:
    account = get_account()
    if account is None:
        return
    User.objects.filter(pk=account.pk).update(failed_logins=0, locked_until=None)
    logger.info("login ok (account %s)", account.pk)
