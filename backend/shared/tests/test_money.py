from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared.money import (
    AmountOutOfRange,
    InvalidAmount,
    display_amount,
    display_rate,
    format_amount,
    parse_amount,
)


@given(st.integers(min_value=-(10**15) + 1, max_value=10**15 - 1), st.sampled_from([0, 2, 3]))
def test_money_round_trips(value: int, units: int) -> None:
    assert parse_amount(format_amount(value, minor_units=units), minor_units=units) == value


@pytest.mark.parametrize(
    "text",
    ["", "+1", "1,000", "1e5", ".5", "1.", "1 2", "0.001", "--1", "\uff11\uff12.\uff13\uff14"],
)
def test_parse_rejects_invalid_amounts(text: str) -> None:
    with pytest.raises(InvalidAmount):
        parse_amount(text, minor_units=2)


@pytest.mark.parametrize("text", ["10000000000000", "-10000000000000", "9" * 5000])
def test_parse_rejects_oversized_amounts(text: str) -> None:
    with pytest.raises(AmountOutOfRange):
        parse_amount(text, minor_units=2)


def test_amount_examples() -> None:
    assert parse_amount("  12.3  ", minor_units=2) == 1230
    assert parse_amount("-0", minor_units=0) == 0
    assert parse_amount("0" * 5000 + "12", minor_units=0) == 12
    assert format_amount(1000, minor_units=2) == "10.00"
    assert format_amount(1500000, minor_units=0) == "1500000"
    assert format_amount(-5, minor_units=2) == "-0.05"
    with pytest.raises(InvalidAmount):
        parse_amount("1000.5", minor_units=0)


@pytest.mark.parametrize(
    ("amount", "units", "expected"),
    [
        (1500000, 0, "1 500 000"),
        (-1234, 2, "-12.34"),
        (-123456789, 2, "-1 234 567.89"),
        (1234567, 3, "1 234.567"),
        (0, 2, "0.00"),
        (-5, 2, "-0.05"),
    ],
)
def test_display_amount_groups_only_whole_digits(amount: int, units: int, expected: str) -> None:
    assert display_amount(amount, minor_units=units) == expected


@pytest.mark.parametrize(
    ("amount", "minor_units", "code", "to_amount", "to_minor_units", "to_code", "expected"),
    [
        (10000, 2, "USD", 2540000, 0, "VND", "1 USD = 25 400 VND"),
        (2540000, 0, "VND", 10000, 2, "USD", "1 USD = 25 400 VND"),
        (3, 0, "A", 4, 0, "B", "1 A = 1.3333 B"),
        (32, 0, "A", 33, 0, "B", "1 A = 1.0313 B"),
        (10, 0, "A", 11, 0, "B", "1 A = 1.1 B"),
        (1, 0, "A", 1, 0, "A", ""),
    ],
)
def test_rate_examples(
    amount: int,
    minor_units: int,
    code: str,
    to_amount: int,
    to_minor_units: int,
    to_code: str,
    expected: str,
) -> None:
    assert (
        display_rate(
            amount=amount,
            minor_units=minor_units,
            code=code,
            to_amount=to_amount,
            to_minor_units=to_minor_units,
            to_code=to_code,
        )
        == expected
    )


@given(
    st.integers(min_value=1, max_value=10**15 - 1),
    st.integers(min_value=0, max_value=3),
    st.integers(min_value=1, max_value=10**15 - 1),
    st.integers(min_value=0, max_value=3),
)
def test_rate_rounds_within_half_the_last_decimal(
    amount: int, units: int, other: int, other_units: int
) -> None:
    a, b = Fraction(amount, 10**units), Fraction(other, 10**other_units)
    expected = max(a, b) / min(a, b)
    rate = display_rate(
        amount=amount,
        minor_units=units,
        code="A",
        to_amount=other,
        to_minor_units=other_units,
        to_code="B",
    )
    left, right = rate.split(" = ")
    assert left == ("1 A" if a <= b else "1 B")
    displayed = Fraction(right.rsplit(" ", 1)[0].replace(" ", ""))
    assert displayed >= 1
    assert abs(displayed - expected) <= Fraction(5, 100000)
