from datetime import date

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.finance import periods
from apps.finance.models import FIRST_OPENED_ON, LAST_OPENED_ON
from apps.finance.periods import (
    InvalidReportMonth,
    InvalidReportMonths,
    InvalidReportWeek,
    InvalidReportYear,
    Period,
    PeriodKind,
    default_period,
    display_range,
    parse_date_range,
    parse_period,
)

TODAY = date(2026, 12, 25)  # Friday in 2026-12-21..2026-12-27
WEEK_REFUSAL = "Chọn một ngày từ 01/01/1900 đến hôm nay."
MONTH_REFUSAL = "Chọn một tháng từ 01/1900 đến tháng này."
MONTHS_REFUSAL = (
    "Chọn từ tháng nào đến tháng nào, từ 01/1900 đến tháng này, "
    "tối đa 60 tháng, tháng đầu không sau tháng cuối."
)
YEAR_REFUSAL = "Chọn một năm từ 1900 đến năm nay."


def test_week_covers_monday_to_sunday_including_year_end_and_bounds() -> None:
    assert parse_period(PeriodKind.WEEK, {"date": "2026-12-31"}, today=date(2026, 12, 31)) == (
        Period(PeriodKind.WEEK, date(2026, 12, 28), date(2027, 1, 3))
    )
    assert parse_period(PeriodKind.WEEK, {"date": "2027-01-01"}, today=date(2027, 1, 3)) == (
        Period(PeriodKind.WEEK, date(2026, 12, 28), date(2027, 1, 3))
    )
    assert parse_period(PeriodKind.WEEK, {"date": "2026-12-21"}, today=TODAY) == (
        Period(PeriodKind.WEEK, date(2026, 12, 21), date(2026, 12, 27))
    )
    assert parse_period(PeriodKind.WEEK, {"date": "2026-12-20"}, today=TODAY) == (
        Period(PeriodKind.WEEK, date(2026, 12, 14), date(2026, 12, 20))
    )
    assert parse_period(PeriodKind.WEEK, {"date": "1900-01-01"}, today=TODAY) == (
        Period(PeriodKind.WEEK, date(1900, 1, 1), date(1900, 1, 7))
    )
    assert parse_period(PeriodKind.WEEK, {"date": "2026-12-25"}, today=TODAY) == (
        Period(PeriodKind.WEEK, date(2026, 12, 21), date(2026, 12, 27))
    )


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-26",  # tomorrow, even though its week has already begun
        "2026-12-27",
        "1899-12-31",
        "2026-02-29",
        "2026-12-32",
        "2026-12-1",
        "2026-12",
        " 2026-12-25",
        "2026-12-25 ",
        "2026/12/25",
        "abc",
        "\uff12\uff10\uff12\uff16-12-25",
    ],
)
def test_week_rejects_future_pre_1900_and_malformed_dates(text: str) -> None:
    with pytest.raises(InvalidReportWeek) as exc:
        parse_period(PeriodKind.WEEK, {"date": text}, today=TODAY)
    assert exc.value.public_message == WEEK_REFUSAL


@pytest.mark.parametrize(
    "text",
    [
        "2026-13",
        "2026-00",
        "abc",
        "2027-01",
        "1899-12",
        "2026-1",
        "2026-12-01",
        " 2026-12",
        "2026-12 ",
        "\uff12\uff10\uff12\uff16-12",
    ],
)
def test_month_rejects_bad_and_out_of_range_values(text: str) -> None:
    with pytest.raises(InvalidReportMonth) as exc:
        parse_period(PeriodKind.MONTH, {"month": text}, today=TODAY)
    assert exc.value.public_message == MONTH_REFUSAL


def test_months_accepts_one_to_sixty_months_and_rejects_sixty_one_or_invalid() -> None:
    assert parse_period(
        PeriodKind.MONTHS, {"from": "2022-01", "to": "2026-12"}, today=TODAY
    ) == Period(PeriodKind.MONTHS, date(2022, 1, 1), date(2026, 12, 31))
    assert parse_period(
        PeriodKind.MONTHS, {"from": "2026-12", "to": "2026-12"}, today=TODAY
    ) == Period(PeriodKind.MONTHS, date(2026, 12, 1), date(2026, 12, 31))
    assert parse_period(
        PeriodKind.MONTHS, {"from": "1900-01", "to": "1900-02"}, today=TODAY
    ) == Period(PeriodKind.MONTHS, date(1900, 1, 1), date(1900, 2, 28))

    for params in (
        {"from": "2021-12", "to": "2026-12"},  # 61 months
        {"from": "2026-12", "to": "2026-11"},  # reversed
        {"from": "2026-07"},  # missing end
        {"from": "2026-07", "to": ""},
        {"to": "2026-12"},  # missing start
        {"from": "", "to": "2026-12"},
        {"from": "2026-12", "to": "2027-01"},  # future month
        {"from": "1899-12", "to": "1900-01"},  # before 1900
        {"from": "bad", "to": "2026-12"},
        {"from": "2026-07", "to": "2026-13"},
        {"from": " 2026-07", "to": "2026-12"},
        {"from": "\uff12\uff10\uff12\uff16-07", "to": "2026-12"},
    ):
        with pytest.raises(InvalidReportMonths) as exc:
            parse_period(PeriodKind.MONTHS, params, today=TODAY)
        assert exc.value.public_message == MONTHS_REFUSAL


def test_year_accepts_1900_to_this_year_and_rejects_others() -> None:
    assert parse_period(PeriodKind.YEAR, {"year": "1900"}, today=TODAY) == Period(
        PeriodKind.YEAR, date(1900, 1, 1), date(1900, 12, 31)
    )
    assert parse_period(PeriodKind.YEAR, {"year": "2026"}, today=TODAY) == Period(
        PeriodKind.YEAR, date(2026, 1, 1), date(2026, 12, 31)
    )
    for text in (
        "1899",
        "2027",
        "26",
        "20260",
        " 2026",
        "2026 ",
        "abcd",
        "+2026",
        "2026-01",
        "\uff12\uff10\uff12\uff16",
    ):
        with pytest.raises(InvalidReportYear) as exc:
            parse_period(PeriodKind.YEAR, {"year": text}, today=TODAY)
        assert exc.value.public_message == YEAR_REFUSAL


def test_defaults_and_boxes_of_other_kinds_are_ignored() -> None:
    other_junk = {
        "date": "bad",
        "month": "bad",
        "from": "bad",
        "to": "bad",
        "year": "bad",
    }
    assert parse_period(PeriodKind.WEEK, other_junk | {"date": ""}, today=TODAY) == Period(
        PeriodKind.WEEK, date(2026, 12, 21), date(2026, 12, 27)
    )
    assert parse_period(PeriodKind.MONTH, other_junk | {"month": ""}, today=TODAY) == Period(
        PeriodKind.MONTH, date(2026, 12, 1), date(2026, 12, 31)
    )
    assert parse_period(
        PeriodKind.MONTHS, other_junk | {"from": "", "to": ""}, today=TODAY
    ) == Period(PeriodKind.MONTHS, date(2026, 7, 1), date(2026, 12, 31))
    assert parse_period(PeriodKind.YEAR, other_junk | {"year": ""}, today=TODAY) == Period(
        PeriodKind.YEAR, date(2026, 1, 1), date(2026, 12, 31)
    )
    # Early 1900 clamps the default 6-month span to 01/1900.
    assert default_period(PeriodKind.MONTHS, today=date(1900, 3, 15)) == Period(
        PeriodKind.MONTHS, date(1900, 1, 1), date(1900, 3, 31)
    )


def test_today_in_2101_caps_defaults_and_keeps_every_link_valid() -> None:
    future_today = date(2101, 2, 1)
    expected = {
        PeriodKind.WEEK: Period(PeriodKind.WEEK, date(2100, 12, 27), date(2101, 1, 2)),
        PeriodKind.MONTH: Period(PeriodKind.MONTH, date(2100, 12, 1), date(2100, 12, 31)),
        PeriodKind.MONTHS: Period(PeriodKind.MONTHS, date(2100, 7, 1), date(2100, 12, 31)),
        PeriodKind.YEAR: Period(PeriodKind.YEAR, date(2100, 1, 1), date(2100, 12, 31)),
    }
    for kind, period in expected.items():
        got = default_period(kind, today=future_today)
        assert got == period
        assert parse_period(kind, got.query_params(), today=future_today) == got
        assert got.next(today=future_today) is None
        prev = got.previous(today=future_today)
        assert prev is not None
        assert parse_period(kind, prev.query_params(), today=future_today) == prev
        assert prev.next(today=future_today) == got

    with pytest.raises(InvalidReportWeek):
        parse_period(PeriodKind.WEEK, {"date": "2101-01-01"}, today=future_today)
    with pytest.raises(InvalidReportMonth):
        parse_period(PeriodKind.MONTH, {"month": "2101-01"}, today=future_today)
    with pytest.raises(InvalidReportMonths):
        parse_period(PeriodKind.MONTHS, {"from": "2100-12", "to": "2101-01"}, today=future_today)
    with pytest.raises(InvalidReportYear):
        parse_period(PeriodKind.YEAR, {"year": "2101"}, today=future_today)


def test_previous_and_next_at_both_limits_for_every_kind() -> None:
    # Lower limit
    w0 = Period(PeriodKind.WEEK, date(1900, 1, 1), date(1900, 1, 7))
    assert w0.previous(today=TODAY) is None
    assert w0.next(today=TODAY) == Period(PeriodKind.WEEK, date(1900, 1, 8), date(1900, 1, 14))

    m0 = Period(PeriodKind.MONTH, date(1900, 1, 1), date(1900, 1, 31))
    assert m0.previous(today=TODAY) is None
    assert m0.next(today=TODAY) == Period(PeriodKind.MONTH, date(1900, 2, 1), date(1900, 2, 28))

    ms0 = Period(PeriodKind.MONTHS, date(1900, 3, 1), date(1900, 8, 31))
    assert ms0.previous(today=TODAY) is None  # 6 months back would start in 09/1899
    assert ms0.next(today=TODAY) == Period(PeriodKind.MONTHS, date(1900, 9, 1), date(1901, 2, 28))

    y0 = Period(PeriodKind.YEAR, date(1900, 1, 1), date(1900, 12, 31))
    assert y0.previous(today=TODAY) is None
    assert y0.next(today=TODAY) == Period(PeriodKind.YEAR, date(1901, 1, 1), date(1901, 12, 31))

    # Upper limit
    wn = Period(PeriodKind.WEEK, date(2026, 12, 21), date(2026, 12, 27))
    assert wn.next(today=TODAY) is None
    assert wn.previous(today=TODAY) == Period(
        PeriodKind.WEEK, date(2026, 12, 14), date(2026, 12, 20)
    )

    mn = Period(PeriodKind.MONTH, date(2026, 12, 1), date(2026, 12, 31))
    assert mn.next(today=TODAY) is None
    assert mn.previous(today=TODAY) == Period(
        PeriodKind.MONTH, date(2026, 11, 1), date(2026, 11, 30)
    )

    msn = Period(PeriodKind.MONTHS, date(2026, 5, 1), date(2026, 10, 31))
    assert msn.next(today=TODAY) is None  # 6 months ahead ends 04/2027 > 12/2026
    assert msn.previous(today=TODAY) == Period(
        PeriodKind.MONTHS, date(2025, 11, 1), date(2026, 4, 30)
    )

    yn = Period(PeriodKind.YEAR, date(2026, 1, 1), date(2026, 12, 31))
    assert yn.next(today=TODAY) is None
    assert yn.previous(today=TODAY) == Period(PeriodKind.YEAR, date(2025, 1, 1), date(2025, 12, 31))


def test_rows_of_each_kind() -> None:
    week = Period(PeriodKind.WEEK, date(2026, 12, 28), date(2027, 1, 3))
    week_rows = week.rows(today=date(2026, 12, 31))
    assert len(week_rows) == 12
    assert week_rows[0] == week
    assert week_rows[-1] == Period(PeriodKind.WEEK, date(2026, 10, 12), date(2026, 10, 18))

    month = Period(PeriodKind.MONTH, date(2026, 2, 1), date(2026, 2, 28))
    month_rows = month.rows(today=TODAY)
    assert len(month_rows) == 12
    assert month_rows[0] == month
    assert month_rows[-1] == Period(PeriodKind.MONTH, date(2025, 3, 1), date(2025, 3, 31))

    five_years = Period(PeriodKind.MONTHS, date(2022, 1, 1), date(2026, 12, 31))
    five_year_rows = five_years.rows(today=TODAY)
    assert len(five_year_rows) == 60
    assert five_year_rows[0] == Period(PeriodKind.MONTH, date(2026, 12, 1), date(2026, 12, 31))
    assert five_year_rows[-1] == Period(PeriodKind.MONTH, date(2022, 1, 1), date(2022, 1, 31))

    this_year = Period(PeriodKind.YEAR, date(2026, 1, 1), date(2026, 12, 31))
    mid_year_rows = this_year.rows(today=date(2026, 6, 15))
    assert [row.first for row in mid_year_rows] == [date(2026, m, 1) for m in range(6, 0, -1)]

    past_year = Period(PeriodKind.YEAR, date(2025, 1, 1), date(2025, 12, 31))
    past_year_rows = past_year.rows(today=date(2026, 6, 15))
    assert [row.first for row in past_year_rows] == [date(2025, m, 1) for m in range(12, 0, -1)]


@st.composite
def _today_and_period(draw: st.DrawFn) -> tuple[date, Period]:
    today = draw(st.dates(min_value=date(1900, 1, 1), max_value=date(2105, 12, 31)))
    latest = min(today, LAST_OPENED_ON)
    kind = draw(st.sampled_from(list(PeriodKind)))
    if kind is PeriodKind.WEEK:
        day = draw(st.dates(min_value=FIRST_OPENED_ON, max_value=latest))
        period = parse_period(kind, {"date": day.isoformat()}, today=today)
    elif kind is PeriodKind.MONTH:
        day = draw(st.dates(min_value=FIRST_OPENED_ON, max_value=latest))
        period = parse_period(kind, {"month": f"{day:%Y-%m}"}, today=today)
    elif kind is PeriodKind.MONTHS:
        end_day = draw(st.dates(min_value=FIRST_OPENED_ON, max_value=latest))
        end_idx = end_day.year * 12 + end_day.month - 1
        min_idx = FIRST_OPENED_ON.year * 12
        max_back = min(periods.MAX_MONTHS - 1, end_idx - min_idx)
        back = draw(st.integers(min_value=0, max_value=max_back))
        start_y, start_m0 = divmod(end_idx - back, 12)
        period = parse_period(
            kind,
            {"from": f"{start_y:04d}-{start_m0 + 1:02d}", "to": f"{end_day:%Y-%m}"},
            today=today,
        )
    else:
        year = draw(st.integers(min_value=FIRST_OPENED_ON.year, max_value=latest.year))
        period = parse_period(kind, {"year": f"{year:04d}"}, today=today)
    return today, period


@settings(max_examples=200)
@given(_today_and_period())
def test_previous_and_next_are_inverses_and_every_link_parses_back(
    pair: tuple[date, Period],
) -> None:
    today, period = pair
    assert parse_period(period.kind, period.query_params(), today=today) == period
    nxt = period.next(today=today)
    if nxt is not None:
        assert nxt.previous(today=today) == period
        assert parse_period(nxt.kind, nxt.query_params(), today=today) == nxt
    prv = period.previous(today=today)
    if prv is not None:
        assert prv.next(today=today) == period
        assert parse_period(prv.kind, prv.query_params(), today=today) == prv


def test_date_range_parsing_and_formatting() -> None:
    assert display_range(date(2026, 12, 21), date(2026, 12, 27)) == "21/12/2026 \u2013 27/12/2026"
    assert parse_date_range("2026-12-21..2026-12-27") == (date(2026, 12, 21), date(2026, 12, 27))
    assert parse_date_range("2026-12-25..2026-12-25") == (date(2026, 12, 25), date(2026, 12, 25))
    assert parse_date_range("2100-12-27..2101-01-02") == (date(2100, 12, 27), date(2101, 1, 2))
    for bad in (
        "",
        "bad",
        "2026-12-21",
        "2026-12-27..2026-12-21",
        "2026-02-29..2026-03-01",
        "2026-12-21..2026-12-27..2026-12-28",
        " 2026-12-21..2026-12-27",
        "\uff12\uff10\uff12\uff16-12-21..2026-12-27",
    ):
        assert parse_date_range(bad) is None
