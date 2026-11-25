import logging
import unicodedata
from datetime import UTC, datetime, timedelta

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import aauthenticate, authenticate, get_user_model
from django.db import connection
from django.test import RequestFactory

from apps.users import services
from apps.users.auth import ThrottledModelBackend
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
    services.record_successful_login(now=T0)
    fail(services.MAX_FAILED_LOGINS - 1)
    services.check_not_locked(now=T0)  # count restarted after the success
    account = get_account()
    assert account is not None
    assert account.locked_until is None


@pytest.mark.django_db
def test_services_do_nothing_before_the_account_exists() -> None:
    fail(services.MAX_FAILED_LOGINS + 1)
    services.check_not_locked(now=T0)
    services.record_successful_login(now=T0)
    assert get_account() is None


@pytest.mark.django_db
def test_attempts_in_flight_when_the_lock_lands_cannot_log_in_or_reset_it() -> None:
    make_account()
    fail(services.MAX_FAILED_LOGINS)  # a parallel attempt locked login meanwhile
    with pytest.raises(services.LoginLocked):
        services.record_successful_login(now=T0)
    fail(1)  # a late failure must not restart the count
    account = get_account()
    assert account is not None
    assert account.locked_until == T0 + services.LOCK_DURATION
    assert account.failed_logins == 0


# --- through Django's authenticate(), as admin and the API use it -------------------


def login(username: str, password: str) -> object:
    request = RequestFactory().post("/admin/login/")
    return authenticate(request, username=username, password=password)


@pytest.mark.django_db
def test_right_password_logs_in() -> None:
    account = make_account()
    assert login(OWNER_USERNAME, OWNER_PASSWORD) == account


@pytest.mark.django_db
def test_username_in_another_unicode_form_logs_in() -> None:
    account = get_user_model().objects.create_superuser(username="Đỗ", password=OWNER_PASSWORD)
    decomposed = unicodedata.normalize("NFD", "Đỗ")
    assert decomposed != "Đỗ"
    assert login(decomposed, OWNER_PASSWORD) == account


@pytest.mark.django_db
def test_async_login_goes_through_the_limit() -> None:
    make_account()
    for _ in range(services.MAX_FAILED_LOGINS):
        assert async_to_sync(aauthenticate)(username=OWNER_USERNAME, password="wrong-pw") is None
    account = get_account()
    assert account is not None
    assert account.locked_until is not None  # the async path counted the failures


@pytest.mark.django_db
def test_wrong_usernames_count_towards_the_lock() -> None:
    make_account()
    for attempt in range(services.MAX_FAILED_LOGINS):
        assert login(f"guess-{attempt}", OWNER_PASSWORD) is None
    assert login(OWNER_USERNAME, OWNER_PASSWORD) is None  # locked, even with the right one


@pytest.mark.django_db
def test_logs_never_contain_usernames_or_passwords(caplog: pytest.LogCaptureFixture) -> None:
    make_account()
    caplog.set_level(logging.DEBUG)
    login(OWNER_USERNAME, OWNER_PASSWORD)
    login("typed-wrong-name", "typed-wrong-password")
    for _ in range(services.MAX_FAILED_LOGINS):
        login(OWNER_USERNAME, "typed-wrong-password")
    text = caplog.text
    assert "login ok" in text
    assert "login locked" in text
    for secret in (OWNER_USERNAME, OWNER_PASSWORD, "typed-wrong-name", "typed-wrong-password"):
        assert secret not in text


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


@pytest.mark.django_db
def test_login_opens_exactly_when_the_lock_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    make_account()
    clock = FakeClock(T0)
    monkeypatch.setattr(ThrottledModelBackend, "clock", clock)
    for _ in range(services.MAX_FAILED_LOGINS):
        login(OWNER_USERNAME, "wrong-pw")
    clock.current = T0 + services.LOCK_DURATION - timedelta(seconds=1)
    assert login(OWNER_USERNAME, OWNER_PASSWORD) is None
    clock.current = T0 + services.LOCK_DURATION
    assert login(OWNER_USERNAME, OWNER_PASSWORD) is not None


def test_transactions_hold_the_write_lock_from_the_start() -> None:
    # The race protection in services relies on BEGIN IMMEDIATE; keep the setting.
    assert connection.settings_dict["OPTIONS"]["transaction_mode"] == "IMMEDIATE"
