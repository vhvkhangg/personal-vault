"""Unit and property tests for pure repeat schedule date calculations."""

from __future__ import annotations

import calendar
from datetime import date, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.finance.models import RepeatUnit
from apps.finance.schedule import due_days, next_due_day


def _brute_force_due_days(
    first_on: date,
    unit: RepeatUnit,
    every: int,
    *,
    start: date,
    end: date,
) -> list[date]:
    """Reference implementation: count one by one from n=0."""
    if first_on > end or start > end:
        return []
    result: list[date] = []
    n = 0
    while True:
        if unit is RepeatUnit.WEEK:
            current = first_on + timedelta(days=7 * every * n)
        elif unit is RepeatUnit.MONTH:
            total = (first_on.year * 12 + (first_on.month - 1)) + every * n
            year, month0 = divmod(total, 12)
            month = month0 + 1
            current = date(year, month, min(first_on.day, calendar.monthrange(year, month)[1]))
        else:
            year = first_on.year + every * n
            day = min(first_on.day, calendar.monthrange(year, first_on.month)[1])
            current = date(year, first_on.month, day)
        if current > end:
            break
        if current >= start:
            result.append(current)
        n += 1
    return result


def test_due_days_jan_31_clips_short_months_and_returns_to_31() -> None:
    days = due_days(
        date(2026, 1, 31),
        RepeatUnit.MONTH,
        1,
        start=date(2026, 1, 1),
        end=date(2026, 5, 31),
    )
    assert days == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
        date(2026, 4, 30),
        date(2026, 5, 31),
    ]


def test_due_days_jan_30_clips_february_and_returns_to_30() -> None:
    days = due_days(
        date(2026, 1, 30),
        RepeatUnit.MONTH,
        1,
        start=date(2026, 1, 1),
        end=date(2026, 4, 30),
    )
    assert days == [
        date(2026, 1, 30),
        date(2026, 2, 28),
        date(2026, 3, 30),
        date(2026, 4, 30),
    ]


def test_due_days_feb_29_yearly_over_leap_cycle() -> None:
    days = due_days(
        date(2024, 2, 29),
        RepeatUnit.YEAR,
        1,
        start=date(2024, 1, 1),
        end=date(2029, 3, 1),
    )
    assert days == [
        date(2024, 2, 29),
        date(2025, 2, 28),
        date(2026, 2, 28),
        date(2027, 2, 28),
        date(2028, 2, 29),
        date(2029, 2, 28),
    ]


def test_due_days_every_2_weeks_over_year_end() -> None:
    days = due_days(
        date(2026, 12, 10),
        RepeatUnit.WEEK,
        2,
        start=date(2026, 12, 1),
        end=date(2027, 1, 25),
    )
    assert days == [
        date(2026, 12, 10),
        date(2026, 12, 24),
        date(2027, 1, 7),
        date(2027, 1, 21),
    ]


def test_due_days_every_3_months() -> None:
    days = due_days(
        date(2026, 1, 31),
        RepeatUnit.MONTH,
        3,
        start=date(2026, 1, 1),
        end=date(2027, 2, 1),
    )
    assert days == [
        date(2026, 1, 31),
        date(2026, 4, 30),
        date(2026, 7, 31),
        date(2026, 10, 31),
        date(2027, 1, 31),
    ]


def test_due_days_bounds_first_after_end_and_exact_last_day() -> None:
    assert (
        due_days(
            date(2027, 2, 1),
            RepeatUnit.MONTH,
            1,
            start=date(2026, 1, 1),
            end=date(2027, 1, 31),
        )
        == []
    )
    assert due_days(
        date(2026, 1, 5),
        RepeatUnit.MONTH,
        1,
        start=date(2026, 3, 5),
        end=date(2026, 3, 5),
    ) == [date(2026, 3, 5)]
    assert (
        due_days(
            date(2026, 1, 5),
            RepeatUnit.MONTH,
            1,
            start=date(2026, 3, 6),
            end=date(2026, 3, 5),
        )
        == []
    )


def test_due_days_jumps_from_1900_to_2100_without_scanning() -> None:
    assert due_days(
        date(1900, 1, 31),
        RepeatUnit.MONTH,
        1,
        start=date(2100, 1, 1),
        end=date(2100, 3, 31),
    ) == [date(2100, 1, 31), date(2100, 2, 28), date(2100, 3, 31)]
    assert due_days(
        date(1900, 1, 1),
        RepeatUnit.WEEK,
        1,
        start=date(2100, 12, 20),
        end=date(2100, 12, 31),
    ) == [date(2100, 12, 20), date(2100, 12, 27)]


def test_due_days_rejects_non_positive_every() -> None:
    with pytest.raises(ValueError, match="every"):
        due_days(
            date(2026, 1, 1), RepeatUnit.MONTH, 0, start=date(2026, 1, 1), end=date(2026, 2, 1)
        )


def test_next_due_day_respects_first_on_start_and_last_on() -> None:
    assert next_due_day(date(2027, 1, 5), RepeatUnit.MONTH, 1, start=date(2026, 12, 28)) == date(
        2027, 1, 5
    )
    assert (
        next_due_day(
            date(2026, 1, 5), RepeatUnit.MONTH, 1, start=date(2026, 3, 6), last_on=date(2026, 3, 5)
        )
        is None
    )
    assert next_due_day(
        date(2026, 1, 5), RepeatUnit.MONTH, 1, start=date(2026, 3, 5), last_on=date(2026, 3, 5)
    ) == date(2026, 3, 5)


@settings(max_examples=250)
@given(
    first_on=st.dates(min_value=date(1995, 1, 1), max_value=date(2030, 12, 31)),
    unit=st.sampled_from(list(RepeatUnit)),
    every=st.integers(min_value=1, max_value=12),
    start_offset=st.integers(min_value=-400, max_value=4000),
    span=st.integers(min_value=-10, max_value=1500),
)
def test_due_days_matches_counting_one_by_one_from_first(
    first_on: date,
    unit: RepeatUnit,
    every: int,
    start_offset: int,
    span: int,
) -> None:
    start = first_on + timedelta(days=start_offset)
    end = start + timedelta(days=span)
    assert due_days(first_on, unit, every, start=start, end=end) == _brute_force_due_days(
        first_on, unit, every, start=start, end=end
    )
