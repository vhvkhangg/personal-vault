"""Partial dates: parsing, display, bounds, validation and field (docs/modules/vault.md)."""

from __future__ import annotations

import calendar
from datetime import date

import pytest
from django.core.exceptions import ValidationError
from hypothesis import given
from hypothesis import strategies as st

from shared.partial_date import (
    INVALID_DATE_MESSAGE,
    PartialDateField,
    first_day,
    last_day,
    parse,
    show,
)


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("", ""),
        ("   ", ""),
        ("2019", "2019"),
        (" 2019 ", "2019"),
        ("1900", "1900"),
        ("5/2019", "2019-05"),
        ("05/2019", "2019-05"),
        ("12/05/2019", "2019-05-12"),
        ("1/5/2019", "2019-05-01"),
        ("29/02/2020", "2020-02-29"),
        ("01/01/1900", "1900-01-01"),
        ("2019-05", "2019-05"),
        ("2019-5", "2019-05"),
        ("2019-05-12", "2019-05-12"),
        ("2019-5-1", "2019-05-01"),
        (" 12/05/2019 ", "2019-05-12"),
    ],
)
def test_parse_accepts_every_supported_form(typed: str, stored: str) -> None:
    assert parse(typed) == stored


@pytest.mark.parametrize(
    "bad",
    [
        "31/02/2019",
        "29/02/2019",
        "13/2019",
        "00/2019",
        "00/05/2019",
        "2019-5-1x",
        "1899",
        "1899-12-31",
        "12/1899",
        "20190",
        "\uff15/2019",
        "\uff12\uff10\uff11\uff19",
        "2019/05",
        "05-2019",
        "2019-13",
        "2019-00",
        "2019-02-29",
        "2019\n05",
        "12 / 05 / 2019",
    ],
)
def test_parse_refuses_invalid_dates_and_non_ascii_digits(bad: str) -> None:
    with pytest.raises(ValueError, match=r"date|year|month|day"):
        parse(bad)


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("", ""),
        ("2019", "2019"),
        ("2019-05", "05/2019"),
        ("2019-05-12", "12/05/2019"),
    ],
)
def test_show_formats_stored_values(stored: str, shown: str) -> None:
    assert show(stored) == shown


@pytest.mark.parametrize("bad", ["05/2019", "2019-5", "1899", "2019-02-29", " 2019 ", "2019\n"])
def test_show_refuses_non_stored_values(bad: str) -> None:
    with pytest.raises(ValueError, match=r"date|year|month|day"):
        show(bad)


@pytest.mark.parametrize(
    ("stored", "start", "end"),
    [
        ("2019", date(2019, 1, 1), date(2019, 12, 31)),
        ("2019-05", date(2019, 5, 1), date(2019, 5, 31)),
        ("2019-02", date(2019, 2, 1), date(2019, 2, 28)),
        ("2020-02", date(2020, 2, 1), date(2020, 2, 29)),
        ("2019-05-12", date(2019, 5, 12), date(2019, 5, 12)),
    ],
)
def test_first_day_and_last_day(stored: str, start: date, end: date) -> None:
    assert first_day(stored) == start
    assert last_day(stored) == end


@pytest.mark.parametrize("bad", ["", "05/2019", "2019-02-29", "1899"])
def test_first_day_and_last_day_refuse_empty_or_invalid(bad: str) -> None:
    with pytest.raises(ValueError, match=r"date|year|month|day"):
        first_day(bad)
    with pytest.raises(ValueError, match=r"date|year|month|day"):
        last_day(bad)


def test_partial_date_field_defaults_and_validator() -> None:
    field = PartialDateField()
    assert (field.max_length, field.blank, field.default) == (10, True, "")
    for ok in ("", "2019", "2019-05", "2019-05-12"):
        field.run_validators(ok)
    for bad in ("05/2019", "2019-5", "1899", "2019-02-29", "2019-05\n", " 2019 "):
        with pytest.raises(ValidationError) as raised:
            field.run_validators(bad)
        assert raised.value.messages == [INVALID_DATE_MESSAGE]


@st.composite
def _stored_partial_dates(draw: st.DrawFn) -> str:
    year = draw(st.integers(min_value=1900, max_value=9999))
    precision = draw(st.sampled_from(("year", "month", "day")))
    if precision == "year":
        return f"{year:04d}"
    month = draw(st.integers(min_value=1, max_value=12))
    if precision == "month":
        return f"{year:04d}-{month:02d}"
    day = draw(st.integers(min_value=1, max_value=calendar.monthrange(year, month)[1]))
    return f"{year:04d}-{month:02d}-{day:02d}"


@given(_stored_partial_dates())
def test_parse_of_show_round_trips_any_day_month_or_year(stored: str) -> None:
    assert parse(show(stored)) == stored
