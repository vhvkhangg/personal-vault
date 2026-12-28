"""Pure calendar period rules and parsing for the finance report (no ORM)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from apps.finance.models import FIRST_OPENED_ON, LAST_OPENED_ON
from apps.vault.selectors import VaultError

FIRST_REPORT_MONTH = FIRST_OPENED_ON
MAX_MONTHS = 60
DEFAULT_MONTHS_SPAN = 6
RECENT_WEEKS = 12
RECENT_MONTHS = 12

_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_MONTH_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}")
_YEAR_TEXT = re.compile(r"[0-9]{4}")


class PeriodKind(StrEnum):
    WEEK = "week"
    MONTH = "month"
    MONTHS = "months"
    YEAR = "year"


PERIOD_KIND_CHOICES: tuple[tuple[PeriodKind, str], ...] = (
    (PeriodKind.WEEK, "Tuần"),
    (PeriodKind.MONTH, "Tháng"),
    (PeriodKind.MONTHS, "Nhiều tháng"),
    (PeriodKind.YEAR, "Năm"),
)


class InvalidReportPeriod(VaultError):
    """Base error for a refused report period."""

    def __init__(self) -> None:
        super().__init__(self.public_message)


class InvalidReportWeek(InvalidReportPeriod):
    public_message = "Chọn một ngày từ 01/01/1900 đến hôm nay."


class InvalidReportMonth(InvalidReportPeriod):
    public_message = "Chọn một tháng từ 01/1900 đến tháng này."


class InvalidReportMonths(InvalidReportPeriod):
    public_message = (
        "Chọn từ tháng nào đến tháng nào, từ 01/1900 đến tháng này, "
        "tối đa 60 tháng, tháng đầu không sau tháng cuối."
    )


class InvalidReportYear(InvalidReportPeriod):
    public_message = "Chọn một năm từ 1900 đến năm nay."


def display_range(first: date, last: date) -> str:
    return f"{first:%d/%m/%Y} \u2013 {last:%d/%m/%Y}"


def parse_date_range(text: str) -> tuple[date, date] | None:
    parts = text.split("..")
    if len(parts) != 2:
        return None
    start_text, end_text = parts
    if _DATE_TEXT.fullmatch(start_text) is None or _DATE_TEXT.fullmatch(end_text) is None:
        return None
    try:
        first = date.fromisoformat(start_text)
        last = date.fromisoformat(end_text)
    except ValueError:
        return None
    if first > last:
        return None
    return first, last


def _offset_month(month: date, offset: int) -> date:
    year, index = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, index + 1, 1)


def _month_last(month: date) -> date:
    return _offset_month(month, 1) - timedelta(days=1)


def _month_span(first: date, last: date) -> int:
    return (last.year - first.year) * 12 + (last.month - first.month) + 1


def _month_period(month: date) -> Period:
    return Period(PeriodKind.MONTH, month, _month_last(month))


def _latest(today: date) -> date:
    return min(today, LAST_OPENED_ON)


@dataclass(frozen=True, slots=True)
class Period:
    kind: PeriodKind
    first: date
    last: date

    @property
    def range_param(self) -> str:
        return f"{self.first:%Y-%m-%d}..{self.last:%Y-%m-%d}"

    @property
    def title(self) -> str:
        match self.kind:
            case PeriodKind.WEEK:
                return f"Báo cáo tuần {display_range(self.first, self.last)}"
            case PeriodKind.MONTH:
                return f"Báo cáo tháng {self.first:%m/%Y}"
            case PeriodKind.MONTHS:
                return f"Báo cáo từ {self.first:%m/%Y} đến {self.last:%m/%Y}"
            case PeriodKind.YEAR:
                return f"Báo cáo năm {self.first:%Y}"

    @property
    def rows_heading(self) -> str:
        match self.kind:
            case PeriodKind.WEEK:
                return "12 tuần gần đây"
            case PeriodKind.MONTH:
                return "12 tháng gần đây"
            case PeriodKind.MONTHS | PeriodKind.YEAR:
                return "Từng tháng"

    @property
    def rows_column_heading(self) -> str:
        return "Tuần" if self.kind is PeriodKind.WEEK else "Tháng"

    def query_params(self) -> dict[str, str]:
        match self.kind:
            case PeriodKind.WEEK:
                return {"kind": self.kind.value, "date": self.first.isoformat()}
            case PeriodKind.MONTH:
                return {"kind": self.kind.value, "month": f"{self.first:%Y-%m}"}
            case PeriodKind.MONTHS:
                return {
                    "kind": self.kind.value,
                    "from": f"{self.first:%Y-%m}",
                    "to": f"{self.last:%Y-%m}",
                }
            case PeriodKind.YEAR:
                return {"kind": self.kind.value, "year": f"{self.first:%Y}"}

    def _shift(self, step: int, *, today: date) -> Period | None:
        latest = _latest(today)
        latest_month = latest.replace(day=1)
        match self.kind:
            case PeriodKind.WEEK:
                delta = timedelta(days=7 * step)
                first, last = self.first + delta, self.last + delta
                if not FIRST_OPENED_ON <= first <= latest:
                    return None
                return Period(PeriodKind.WEEK, first, last)
            case PeriodKind.MONTH:
                first = _offset_month(self.first, step)
                if not FIRST_REPORT_MONTH <= first <= latest_month:
                    return None
                return _month_period(first)
            case PeriodKind.MONTHS:
                span = _month_span(self.first, self.last)
                first = _offset_month(self.first, step * span)
                end_month = _offset_month(self.last.replace(day=1), step * span)
                if not (FIRST_REPORT_MONTH <= first <= end_month <= latest_month):
                    return None
                return Period(PeriodKind.MONTHS, first, _month_last(end_month))
            case PeriodKind.YEAR:
                year = self.first.year + step
                if not FIRST_OPENED_ON.year <= year <= latest.year:
                    return None
                return Period(PeriodKind.YEAR, date(year, 1, 1), date(year, 12, 31))

    def previous(self, *, today: date) -> Period | None:
        return self._shift(-1, today=today)

    def next(self, *, today: date) -> Period | None:
        return self._shift(1, today=today)

    def rows(self, *, today: date) -> tuple[Period, ...]:
        match self.kind:
            case PeriodKind.WEEK:
                return tuple(
                    Period(
                        PeriodKind.WEEK,
                        self.first - timedelta(days=7 * offset),
                        self.last - timedelta(days=7 * offset),
                    )
                    for offset in range(RECENT_WEEKS)
                )
            case PeriodKind.MONTH:
                return tuple(
                    _month_period(_offset_month(self.first, -offset))
                    for offset in range(RECENT_MONTHS)
                )
            case PeriodKind.MONTHS:
                end_month = self.last.replace(day=1)
                span = _month_span(self.first, self.last)
                return tuple(_month_period(_offset_month(end_month, -i)) for i in range(span))
            case PeriodKind.YEAR:
                latest_month = _latest(today).replace(day=1)
                end_month = min(date(self.first.year, 12, 1), latest_month)
                span = _month_span(self.first, end_month)
                return tuple(_month_period(_offset_month(end_month, -i)) for i in range(span))


def _parse_month_text(text: str, error: type[InvalidReportPeriod]) -> date:
    if _MONTH_TEXT.fullmatch(text) is None:
        raise error
    try:
        return date.fromisoformat(f"{text}-01")
    except ValueError:
        raise error from None


def _parse_week(params: Mapping[str, str | None], today: date) -> Period:
    latest = _latest(today)
    text = params.get("date")
    if not text:
        day = latest
    else:
        if _DATE_TEXT.fullmatch(text) is None:
            raise InvalidReportWeek
        try:
            day = date.fromisoformat(text)
        except ValueError:
            raise InvalidReportWeek from None
        if not FIRST_OPENED_ON <= day <= latest:
            raise InvalidReportWeek
    monday = day - timedelta(days=day.weekday())
    return Period(PeriodKind.WEEK, monday, monday + timedelta(days=6))


def _parse_month(params: Mapping[str, str | None], today: date) -> Period:
    latest_month = _latest(today).replace(day=1)
    text = params.get("month")
    if not text:
        month = latest_month
    else:
        month = _parse_month_text(text, InvalidReportMonth)
        if not FIRST_REPORT_MONTH <= month <= latest_month:
            raise InvalidReportMonth
    return _month_period(month)


def _parse_months(params: Mapping[str, str | None], today: date) -> Period:
    latest_month = _latest(today).replace(day=1)
    start_text = params.get("from")
    end_text = params.get("to")
    if not start_text and not end_text:
        end_month = latest_month
        start_month = max(
            FIRST_REPORT_MONTH, _offset_month(latest_month, -(DEFAULT_MONTHS_SPAN - 1))
        )
    elif not start_text or not end_text:
        raise InvalidReportMonths
    else:
        start_month = _parse_month_text(start_text, InvalidReportMonths)
        end_month = _parse_month_text(end_text, InvalidReportMonths)
        if not (FIRST_REPORT_MONTH <= start_month <= end_month <= latest_month):
            raise InvalidReportMonths
        if _month_span(start_month, end_month) > MAX_MONTHS:
            raise InvalidReportMonths
    return Period(PeriodKind.MONTHS, start_month, _month_last(end_month))


def _parse_year(params: Mapping[str, str | None], today: date) -> Period:
    latest_year = _latest(today).year
    text = params.get("year")
    if not text:
        year = latest_year
    else:
        if _YEAR_TEXT.fullmatch(text) is None:
            raise InvalidReportYear
        year = int(text)
        if not FIRST_OPENED_ON.year <= year <= latest_year:
            raise InvalidReportYear
    return Period(PeriodKind.YEAR, date(year, 1, 1), date(year, 12, 31))


# Pattern: Strategy — one parser per report period kind.
PeriodParser = Callable[[Mapping[str, str | None], date], Period]
_PARSERS: dict[PeriodKind, PeriodParser] = {
    PeriodKind.WEEK: _parse_week,
    PeriodKind.MONTH: _parse_month,
    PeriodKind.MONTHS: _parse_months,
    PeriodKind.YEAR: _parse_year,
}


def parse_period(
    kind: PeriodKind,
    params: Mapping[str, str | None],
    *,
    today: date,
) -> Period:
    return _PARSERS[kind](params, today)


def default_period(kind: PeriodKind, *, today: date) -> Period:
    return parse_period(kind, {}, today=today)
