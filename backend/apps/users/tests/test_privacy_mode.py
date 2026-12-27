"""The single function that decides PUBLIC vs PRIVATE (docs/privacy.md)."""

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from apps.users import selectors, services
from shared.privacy import PrivacyMode

NOW = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)


def session(unlocked: datetime, last: datetime, *, process: object = None) -> dict[str, object]:
    return {
        selectors.UNLOCKED_AT_KEY: unlocked.isoformat(),
        selectors.LAST_ACTION_KEY: last.isoformat(),
        selectors.PROCESS_KEY: selectors.PROCESS_ID if process is None else process,
    }


def mode(data: dict[str, object], now: datetime = NOW) -> PrivacyMode:
    return selectors.privacy_mode(data, now=now)


def test_empty_session_is_public() -> None:
    assert not hasattr(selectors, "PROCESS_STARTED_AT")
    assert mode({}) is PrivacyMode.PUBLIC


def test_fresh_unlock_is_private() -> None:
    assert mode(session(NOW, NOW)) is PrivacyMode.PRIVATE


def test_idle_timeout_ends_private() -> None:
    unlocked = NOW - timedelta(hours=1)
    almost = NOW - selectors.IDLE_TIMEOUT + timedelta(seconds=1)
    assert mode(session(unlocked, almost)) is PrivacyMode.PRIVATE
    assert mode(session(unlocked, NOW - selectors.IDLE_TIMEOUT)) is PrivacyMode.PUBLIC


def test_session_from_another_process_is_public_even_when_clock_moved_back() -> None:
    unlocked_at_1005 = datetime(2026, 6, 1, 10, 5, tzinfo=UTC)
    request_at_1006 = datetime(2026, 6, 1, 10, 6, tzinfo=UTC)
    other_process = "0" * 32 if selectors.PROCESS_ID != "0" * 32 else "1" * 32
    assert (
        mode(
            session(unlocked_at_1005, unlocked_at_1005, process=other_process), now=request_at_1006
        )
        is PrivacyMode.PUBLIC
    )
    assert mode(session(NOW, NOW, process=other_process), now=NOW) is PrivacyMode.PUBLIC


def test_activity_in_the_future_is_public() -> None:
    assert mode(session(NOW, NOW + timedelta(minutes=1))) is PrivacyMode.PUBLIC


def test_malformed_or_missing_values_are_public() -> None:
    good = NOW.isoformat()
    naive = NOW.replace(tzinfo=None).isoformat()
    bad_values: list[object] = [None, 123, "garbage", "", naive, ["x"]]
    for bad in bad_values:
        for data in (
            {
                selectors.UNLOCKED_AT_KEY: bad,
                selectors.LAST_ACTION_KEY: good,
                selectors.PROCESS_KEY: selectors.PROCESS_ID,
            },
            {
                selectors.UNLOCKED_AT_KEY: good,
                selectors.LAST_ACTION_KEY: bad,
                selectors.PROCESS_KEY: selectors.PROCESS_ID,
            },
        ):
            assert mode(data) is PrivacyMode.PUBLIC
    for bad_process in (None, 123, "", "\x80", "tiếng việt", ["x"], b"bytes", True):
        assert (
            mode(
                {
                    selectors.UNLOCKED_AT_KEY: good,
                    selectors.LAST_ACTION_KEY: good,
                    selectors.PROCESS_KEY: bad_process,
                }
            )
            is PrivacyMode.PUBLIC
        )
    assert (
        mode({selectors.UNLOCKED_AT_KEY: good, selectors.LAST_ACTION_KEY: good})
        is PrivacyMode.PUBLIC
    )
    assert (
        mode({selectors.UNLOCKED_AT_KEY: good, selectors.PROCESS_KEY: selectors.PROCESS_ID})
        is PrivacyMode.PUBLIC
    )


aware_times = st.datetimes(
    min_value=datetime(2025, 1, 1), max_value=datetime(2027, 1, 1), timezones=st.just(UTC)
)
session_values = st.one_of(
    st.none(), st.integers(), st.text(max_size=30), aware_times.map(datetime.isoformat)
)
process_values = st.one_of(
    st.none(),
    st.integers(),
    st.text(max_size=40),
    st.deferred(lambda: st.just(selectors.PROCESS_ID)),
)


@given(unlocked=session_values, last=session_values, process=process_values, now=aware_times)
def test_private_only_when_every_condition_holds(
    unlocked: object, last: object, process: object, now: datetime
) -> None:
    data = {
        selectors.UNLOCKED_AT_KEY: unlocked,
        selectors.LAST_ACTION_KEY: last,
        selectors.PROCESS_KEY: process,
    }
    result = selectors.privacy_mode(data, now=now)
    if result is PrivacyMode.PRIVATE:
        assert isinstance(unlocked, str)
        assert isinstance(last, str)
        assert isinstance(process, str)
        assert process == selectors.PROCESS_ID
        unlocked_at = datetime.fromisoformat(unlocked)
        last_action = datetime.fromisoformat(last)
        assert unlocked_at <= last_action <= now
        assert now - last_action < selectors.IDLE_TIMEOUT


def test_touch_never_moves_last_action_back() -> None:
    data = session(NOW, NOW + timedelta(minutes=2))
    services.touch(data, now=NOW + timedelta(minutes=1))
    assert data[selectors.LAST_ACTION_KEY] == (NOW + timedelta(minutes=2)).isoformat()
    services.touch(data, now=NOW + timedelta(minutes=3))
    assert data[selectors.LAST_ACTION_KEY] == (NOW + timedelta(minutes=3)).isoformat()
