import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared.money import (
    AmountOutOfRange,
    InvalidAmount,
    display_amount,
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
