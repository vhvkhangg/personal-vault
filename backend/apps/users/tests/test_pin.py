"""PIN rules: setting, unlocking, the attempt limit and locking (users.md → Slice 2)."""

import logging
from datetime import UTC, datetime, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.users import selectors, services
from apps.users.tests.factories import OWNER_PASSWORD, make_account
from shared.privacy import PrivacyMode

PIN = "271828"
T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def mode(session: dict[str, object], now: datetime = T0) -> PrivacyMode:
    return selectors.privacy_mode(session, now=now)


@pytest.fixture
def account_with_pin() -> None:
    make_account()
    services.set_pin(password=OWNER_PASSWORD, new_pin=PIN, now=T0, mode=PrivacyMode.PUBLIC)


# --- setting the PIN -------------------------------------------------------------


@pytest.mark.django_db
def test_set_pin_stores_only_a_hash() -> None:
    make_account()
    services.set_pin(password=OWNER_PASSWORD, new_pin=PIN, now=T0, mode=PrivacyMode.PUBLIC)
    account = selectors.get_account()
    assert account is not None
    assert account.pin_hash
    assert PIN not in account.pin_hash


@pytest.mark.django_db
def test_set_pin_needs_the_password_and_counts_towards_the_login_limit() -> None:
    make_account()
    for _ in range(services.MAX_FAILED_LOGINS):
        with pytest.raises(services.WrongPassword):
            services.set_pin(
                password="not-the-password", new_pin=PIN, now=T0, mode=PrivacyMode.PUBLIC
            )
    with pytest.raises(services.LoginLocked):
        services.check_not_locked(now=T0)
    with pytest.raises(services.WrongPassword):  # locked: even the right password fails
        services.set_pin(password=OWNER_PASSWORD, new_pin=PIN, now=T0, mode=PrivacyMode.PUBLIC)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "pin",
    ["12345", "1234567", "abcdef", "12 456", "٣٨٢٩١٤", "000000", "777777", "123456", "654321",
     "012345", "987654"],
)  # fmt: skip
def test_invalid_or_trivial_pins_are_rejected(pin: str) -> None:
    make_account()
    with pytest.raises(services.InvalidPin):
        services.set_pin(password=OWNER_PASSWORD, new_pin=pin, now=T0, mode=PrivacyMode.PUBLIC)


@pytest.mark.django_db
def test_password_with_spaces_works_on_the_set_pin_page(client: object) -> None:
    from django.contrib.auth import get_user_model
    from django.test import Client

    account = get_user_model().objects.create_superuser(
        username="owner", password=" spaced password "
    )
    web = Client()
    web.force_login(account)
    response = web.post(
        "/privacy/pin/",
        {"password": " spaced password ", "new_pin": PIN, "confirm_pin": PIN},
    )
    assert response.status_code == 302
    assert selectors.account_has_pin()


@pytest.mark.django_db
@pytest.mark.usefixtures("account_with_pin")
def test_changing_an_existing_pin_needs_private_mode() -> None:
    with pytest.raises(services.PinChangeNeedsPrivate):
        services.set_pin(password=OWNER_PASSWORD, new_pin="582047", now=T0, mode=PrivacyMode.PUBLIC)
    services.set_pin(password=OWNER_PASSWORD, new_pin="582047", now=T0, mode=PrivacyMode.PRIVATE)
    session: dict[str, object] = {}
    services.unlock(session, pin="582047", now=T0)
    assert mode(session) is PrivacyMode.PRIVATE


@pytest.mark.django_db
@pytest.mark.usefixtures("account_with_pin")
def test_reset_pin_command_forgets_the_pin() -> None:
    output = StringIO()
    call_command("reset_pin", "--yes", stdout=output)
    assert output.getvalue() == "Đã quên PIN. Đăng nhập rồi đặt PIN mới tại /privacy/pin/.\n"
    assert not selectors.account_has_pin()
    output = StringIO()
    call_command("reset_pin", "--yes", stdout=output)
    assert output.getvalue() == "Chưa có PIN nào; không thay đổi gì.\n"
    # The first PIN can then be set again with the password alone.
    services.set_pin(password=OWNER_PASSWORD, new_pin="582047", now=T0, mode=PrivacyMode.PUBLIC)
    assert selectors.account_has_pin()


@pytest.mark.django_db
@pytest.mark.usefixtures("account_with_pin")
def test_reset_pin_command_asks_for_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(prompt: str) -> str:
        assert prompt == "Gõ RESET để quên PIN hiện tại: "
        return "no"

    monkeypatch.setattr("builtins.input", refuse)
    with pytest.raises(CommandError) as error:
        call_command("reset_pin", stdout=StringIO())
    assert str(error.value) == "Chưa thay đổi gì."
    assert selectors.account_has_pin()


# --- unlocking and locking -----------------------------------------------------


@pytest.mark.django_db
@pytest.mark.usefixtures("account_with_pin")
def test_right_pin_unlocks_and_lock_ends_private() -> None:
    session: dict[str, object] = {}
    services.unlock(session, pin=PIN, now=T0)
    assert session[selectors.PROCESS_KEY] == selectors.PROCESS_ID
    assert mode(session) is PrivacyMode.PRIVATE
    services.lock(session)
    assert selectors.PROCESS_KEY not in session
    assert mode(session) is PrivacyMode.PUBLIC


@pytest.mark.django_db
@pytest.mark.usefixtures("account_with_pin")
def test_wrong_pin_is_rejected() -> None:
    session: dict[str, object] = {}
    with pytest.raises(services.PinRejected):
        services.unlock(session, pin="314159", now=T0)
    assert mode(session) is PrivacyMode.PUBLIC


@pytest.mark.django_db
@pytest.mark.usefixtures("account_with_pin")
def test_five_wrong_pins_lock_the_pin_for_fifteen_minutes() -> None:
    session: dict[str, object] = {}
    for _ in range(services.MAX_FAILED_PINS):
        with pytest.raises(services.PinRejected):
            services.unlock(session, pin="314159", now=T0)
    with pytest.raises(services.PinRejected):  # the right PIN is refused while locked
        services.unlock(
            session, pin=PIN, now=T0 + services.PIN_LOCK_DURATION - timedelta(seconds=1)
        )
    services.unlock(session, pin=PIN, now=T0 + services.PIN_LOCK_DURATION)
    assert mode(session, now=T0 + services.PIN_LOCK_DURATION) is PrivacyMode.PRIVATE
    services.check_not_locked(now=T0)  # login itself is not affected


@pytest.mark.django_db
def test_unlock_without_a_pin_set_is_rejected() -> None:
    make_account()
    with pytest.raises(services.PinNotSet):
        services.unlock({}, pin=PIN, now=T0)


@pytest.mark.django_db
@pytest.mark.usefixtures("account_with_pin")
def test_pins_never_reach_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    session: dict[str, object] = {}
    with pytest.raises(services.PinRejected):
        services.unlock(session, pin="314159", now=T0)
    services.unlock(session, pin=PIN, now=T0)
    assert "privacy unlocked" in caplog.text
    assert PIN not in caplog.text
    assert "314159" not in caplog.text
