"""Pure repeat schedule date calculations (no models beyond RepeatUnit, no DB)."""

from __future__ import annotations

import calendar
from datetime import date, timedelta

from apps.finance.models import LAST_OPENED_ON, RepeatUnit


def _nth_day(first_on: date, unit: RepeatUnit, every: int, n: int) -> date | None:
    """Return the n-th scheduled date counted from `first_on` (n >= 0), or None on date overflow."""
    if unit is RepeatUnit.WEEK:
        offset = 7 * every * n
        if offset > (date.max - first_on).days:
            return None
        return first_on + timedelta(days=offset)
    if unit is RepeatUnit.MONTH:
        total_months = (first_on.year * 12 + (first_on.month - 1)) + every * n
        year, month0 = divmod(total_months, 12)
        if year > date.max.year:
            return None
        month = month0 + 1
        return date(year, month, min(first_on.day, calendar.monthrange(year, month)[1]))
    year = first_on.year + every * n
    if year > date.max.year:
        return None
    return date(
        year, first_on.month, min(first_on.day, calendar.monthrange(year, first_on.month)[1])
    )


def _first_index_at_or_after(first_on: date, unit: RepeatUnit, every: int, start: date) -> int:
    """Smallest n >= 0 with `_nth_day(first_on, unit, every, n) >= start`, jumped in O(1)."""
    effective = max(start, first_on)
    if unit is RepeatUnit.WEEK:
        step = 7 * every
        delta = (effective - first_on).days
        return (delta + step - 1) // step
    if unit is RepeatUnit.MONTH:
        m0 = first_on.year * 12 + (first_on.month - 1)
        ms = effective.year * 12 + (effective.month - 1)
        n = (ms - m0) // every
    else:
        n = (effective.year - first_on.year) // every
    candidate = _nth_day(first_on, unit, every, n)
    if candidate is not None and candidate < effective:
        return n + 1
    return n


def due_days(
    first_on: date,
    unit: RepeatUnit | str,
    every: int,
    *,
    start: date,
    end: date,
) -> list[date]:
    """Scheduled days in `[start, end]`, counted from `first_on` and jumping directly to `start`."""
    if every < 1:
        raise ValueError("every must be at least 1")
    repeat_unit = RepeatUnit(unit)
    if first_on > end or start > end:
        return []
    n = _first_index_at_or_after(first_on, repeat_unit, every, start)
    days: list[date] = []
    while True:
        current = _nth_day(first_on, repeat_unit, every, n)
        if current is None or current > end:
            break
        days.append(current)
        n += 1
    return days


def next_due_day(
    first_on: date,
    unit: RepeatUnit | str,
    every: int,
    *,
    start: date,
    last_on: date | None = None,
) -> date | None:
    """Earliest scheduled day on or after `start` (up to `last_on` and 31/12/2100), or None."""
    if every < 1:
        raise ValueError("every must be at least 1")
    repeat_unit = RepeatUnit(unit)
    bound = LAST_OPENED_ON if last_on is None else min(last_on, LAST_OPENED_ON)
    if first_on > bound or start > bound:
        return None
    n = _first_index_at_or_after(first_on, repeat_unit, every, start)
    current = _nth_day(first_on, repeat_unit, every, n)
    if current is None or current > bound:
        return None
    return current
