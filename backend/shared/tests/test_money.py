import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared.money import AmountOutOfRange, InvalidAmount, format_amount, parse_amount


@given(st.integers(min_value=-(10**15) + 1, max_value=10**15 - 1), st.sampled_from([0, 2, 3]))
def test_money_round_trips(value: int, units: int) -> None:
    assert parse_amount(format_amount(value, minor_units=units), minor_units=units) == value


@pytest.mark.parametrize("text", ["", "+1", "1,000", "1e5", ".5", "1.", "1 2", "0.001", "--1"])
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
