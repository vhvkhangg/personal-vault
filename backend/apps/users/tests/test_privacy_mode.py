"""The single function that decides PUBLIC vs PRIVATE (docs/privacy.md)."""

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from apps.users import selectors
from shared.privacy import PrivacyMode

STARTED = datetime(2026, 6, 1, 8, 0, tzinfo=UTC)
NOW = STARTED + timedelta(hours=2)


def session(unlocked: datetime, last: datetime) -> dict[str, object]:
    return {
        selectors.UNLOCKED_AT_KEY: unlocked.isoformat(),
        selectors.LAST_ACTION_KEY: last.isoformat(),
    }


def mode(data: dict[str, object], now: datetime = NOW) -> PrivacyMode:
    return selectors.privacy_mode(data, now=now, started_at=STARTED)


def test_empty_session_is_public() -> None:
    assert mode({}) is PrivacyMode.PUBLIC


def test_fresh_unlock_is_private() -> None:
    assert mode(session(NOW, NOW)) is PrivacyMode.PRIVATE


def test_idle_timeout_ends_private() -> None:
    unlocked = NOW - timedelta(hours=1)
    almost = NOW - selectors.IDLE_TIMEOUT + timedelta(seconds=1)
    assert mode(session(unlocked, almost)) is PrivacyMode.PRIVATE
    assert mode(session(unlocked, NOW - selectors.IDLE_TIMEOUT)) is PrivacyMode.PUBLIC


def test_unlock_from_before_the_app_started_is_public() -> None:
    before = STARTED - timedelta(seconds=1)
    assert mode(session(before, NOW)) is PrivacyMode.PUBLIC


def test_activity_in_the_future_is_public() -> None:
    assert mode(session(NOW, NOW + timedelta(minutes=1))) is PrivacyMode.PUBLIC


def test_malformed_values_are_public() -> None:
    good = NOW.isoformat()
    naive = NOW.replace(tzinfo=None).isoformat()
    bad_values: list[object] = [None, 123, "garbage", "", naive, ["x"]]
    for bad in bad_values:
        for data in (
            {selectors.UNLOCKED_AT_KEY: bad, selectors.LAST_ACTION_KEY: good},
            {selectors.UNLOCKED_AT_KEY: good, selectors.LAST_ACTION_KEY: bad},
        ):
            assert mode(data) is PrivacyMode.PUBLIC
    assert mode({selectors.UNLOCKED_AT_KEY: good}) is PrivacyMode.PUBLIC


aware_times = st.datetimes(
    min_value=datetime(2025, 1, 1), max_value=datetime(2027, 1, 1), timezones=st.just(UTC)
)
session_values = st.one_of(
    st.none(), st.integers(), st.text(max_size=30), aware_times.map(datetime.isoformat)
)


@given(unlocked=session_values, last=session_values, now=aware_times)
def test_private_only_when_every_condition_holds(
    unlocked: object, last: object, now: datetime
) -> None:
    data = {selectors.UNLOCKED_AT_KEY: unlocked, selectors.LAST_ACTION_KEY: last}
    result = selectors.privacy_mode(data, now=now, started_at=STARTED)
    if result is PrivacyMode.PRIVATE:
        assert isinstance(unlocked, str)
        assert isinstance(last, str)
        unlocked_at = datetime.fromisoformat(unlocked)
        last_action = datetime.fromisoformat(last)
        assert unlocked_at > STARTED
        assert unlocked_at <= last_action <= now
        assert now - last_action < selectors.IDLE_TIMEOUT
