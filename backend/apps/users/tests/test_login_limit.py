from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import authenticate
from django.test import RequestFactory

from apps.users import services
from apps.users.selectors import get_account
from apps.users.tests.factories import OWNER_PASSWORD, OWNER_USERNAME, make_account

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def fail(times: int, *, now: datetime = T0) -> None:
    for _ in range(times):
        services.record_failed_login(now=now)


@pytest.mark.django_db
def test_four_failures_do_not_lock() -> None:
    make_account()
    fail(services.MAX_FAILED_LOGINS - 1)
    services.check_not_locked(now=T0)  # does not raise


@pytest.mark.django_db
def test_fifth_failure_locks_for_fifteen_minutes() -> None:
    make_account()
    fail(services.MAX_FAILED_LOGINS)
    with pytest.raises(services.LoginLocked):
        services.check_not_locked(now=T0 + services.LOCK_DURATION - timedelta(seconds=1))
    services.check_not_locked(now=T0 + services.LOCK_DURATION)  # lock is over


@pytest.mark.django_db
def test_lock_resets_the_failure_count() -> None:
    make_account()
    fail(services.MAX_FAILED_LOGINS)
    account = get_account()
    assert account is not None
    assert account.failed_logins == 0
    assert account.locked_until == T0 + services.LOCK_DURATION


@pytest.mark.django_db
def test_success_resets_failures_and_lock() -> None:
    make_account()
    fail(services.MAX_FAILED_LOGINS - 1)
    services.record_successful_login()
    fail(services.MAX_FAILED_LOGINS - 1)
    services.check_not_locked(now=T0)  # count restarted after the success
    account = get_account()
    assert account is not None
    assert account.locked_until is None


@pytest.mark.django_db
def test_services_do_nothing_before_the_account_exists() -> None:
    fail(services.MAX_FAILED_LOGINS + 1)
    services.check_not_locked(now=T0)
    services.record_successful_login()
    assert get_account() is None


# --- through Django's authenticate(), as admin and the API use it -------------------


def login(username: str, password: str) -> object:
    request = RequestFactory().post("/admin/login/")
    return authenticate(request, username=username, password=password)


@pytest.mark.django_db
def test_right_password_logs_in() -> None:
    account = make_account()
    assert login(OWNER_USERNAME, OWNER_PASSWORD) == account


@pytest.mark.django_db
def test_wrong_usernames_count_towards_the_lock() -> None:
    make_account()
    for attempt in range(services.MAX_FAILED_LOGINS):
        assert login(f"guess-{attempt}", OWNER_PASSWORD) is None
    assert login(OWNER_USERNAME, OWNER_PASSWORD) is None  # locked, even with the right one


@pytest.mark.django_db
def test_locked_login_opens_again_after_the_lock() -> None:
    make_account()
    fail(services.MAX_FAILED_LOGINS, now=T0 - services.LOCK_DURATION - timedelta(minutes=1))
    assert login(OWNER_USERNAME, OWNER_PASSWORD) is not None
