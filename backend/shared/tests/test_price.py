import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared.money import AMOUNT_LIMIT
from shared.price import InvalidPrice, parse_price, price_input, price_text, rescale_price


@pytest.mark.parametrize(
    ("text", "minor_units", "expected"),
    [
        ("", 0, None),
        ("   ", 0, None),
        ("", 2, None),
        ("45.000", 0, (45_000, None)),
        ("45,000", 0, (45_000, None)),
        ("45 000", 0, (45_000, None)),
        ("45000", 0, (45_000, None)),
        ("1.000.000", 0, (1_000_000, None)),
        ("1,000,000", 0, (1_000_000, None)),
        ("1 000 000", 0, (1_000_000, None)),
        ("50.000 - 80.000", 0, (50_000, 80_000)),
        ("50.000-80.000", 0, (50_000, 80_000)),
        ("50k-80k", 0, (50_000, 80_000)),
        ("50K \u2013 80K", 0, (50_000, 80_000)),
        ("50k", 0, (50_000, None)),
        ("0", 0, (0, None)),
        ("0 - 50.000", 0, (0, 50_000)),
        ("70-70", 0, (70, None)),
        ("50k - 50K", 0, (50_000, None)),
        ("  50 000  \u2013  80 000  ", 0, (50_000, 80_000)),
        ("12.34", 2, (1_234, None)),
        ("1,250.50", 2, (125_050, None)),
        ("1.5k", 2, (150_000, None)),
        ("1.5k - 2.5K", 2, (150_000, 250_000)),
        ("0", 2, (0, None)),
        ("12.345", 3, (12_345, None)),
        ("1,250.500", 3, (1_250_500, None)),
        ("1.5k", 3, (1_500_000, None)),
        (str(AMOUNT_LIMIT - 1), 0, (AMOUNT_LIMIT - 1, None)),
    ],
)
def test_parse_price_accepts_valid_forms(
    text: str, minor_units: int, expected: tuple[int, int | None] | None
) -> None:
    assert parse_price(text, minor_units=minor_units) == expected


@pytest.mark.parametrize(
    ("text", "minor_units"),
    [
        ("45.00", 0),
        ("4.5000", 0),
        ("45.000,5", 0),
        ("1.000 000", 0),
        ("1.5k", 0),
        ("0.500", 0),
        ("1  000", 0),
        ("50 k", 0),
        ("50-80k", 0),
        ("50k-80", 0),
        ("80-50", 0),
        ("-5", 0),
        ("+5", 0),
        ("5đ", 0),
        ("1e3", 0),
        ("١٢", 0),
        ("5 - ", 0),
        (" - 5", 0),
        ("1-2-3", 0),
        ("12.345", 2),
        ("1 250.50", 2),
        (".5", 2),
        (".5", 0),
        ("12.", 2),
        ("1.234k", 2),
        ("12.3456", 3),
        (str(AMOUNT_LIMIT), 0),
        ("1000000000000k", 0),
        ("10000000000000", 2),
        ("10000000000k", 2),
        ("50\n-\n80", 0),
        (" " * 61, 0),
    ],
)
def test_parse_price_refuses_invalid_forms(text: str, minor_units: int) -> None:
    with pytest.raises(InvalidPrice):
        parse_price(text, minor_units=minor_units)
    assert issubclass(InvalidPrice, ValueError)


def test_parse_price_refuses_very_long_text_at_once() -> None:
    huge = "1" * 100_000
    started = time.monotonic()
    with pytest.raises(InvalidPrice):
        parse_price(huge, minor_units=0)
    assert time.monotonic() - started < 0.2


@pytest.mark.parametrize(
    ("low", "high", "minor_units", "code", "expected"),
    [
        (0, None, 0, "VND", "Miễn phí"),
        (0, None, 2, "USD", "Miễn phí"),
        (0, 50_000, 0, "VND", "0 \u2013 50.000 VND"),
        (45_000, None, 0, "VND", "45.000 VND"),
        (50_000, 80_000, 0, "VND", "50.000 \u2013 80.000 VND"),
        (1_250_000, None, 0, "VND", "1.250.000 VND"),
        (125_050, None, 2, "USD", "1,250.50 USD"),
        (1_234, 5_678, 2, "USD", "12.34 \u2013 56.78 USD"),
        (1_250_500, None, 3, "KWD", "1,250.500 KWD"),
    ],
)
def test_price_text_formats_for_display(
    low: int, high: int | None, minor_units: int, code: str, expected: str
) -> None:
    assert price_text(low, high, minor_units=minor_units, code=code) == expected


@pytest.mark.parametrize(
    ("low", "high", "minor_units", "expected"),
    [
        (0, None, 0, "0"),
        (0, 50_000, 0, "0 - 50.000"),
        (45_000, None, 0, "45.000"),
        (50_000, 80_000, 0, "50.000 - 80.000"),
        (125_050, None, 2, "1,250.50"),
        (450, None, 2, "4.50"),
        (5_000, None, 3, "5.000"),
        (1_250_500, 2_000_000, 3, "1,250.500 - 2,000.000"),
    ],
)
def test_price_input_groups_as_typed(
    low: int, high: int | None, minor_units: int, expected: str
) -> None:
    assert price_input(low, high, minor_units=minor_units) == expected


@pytest.mark.parametrize(
    ("low", "high", "old_units", "new_units", "expected"),
    [
        (50_000, None, 0, 2, (5_000_000, None)),
        (50_000, 80_000, 0, 2, (5_000_000, 8_000_000)),
        (5_000, None, 3, 0, (5, None)),
        (5_000, 12_000, 3, 0, (5, 12)),
        (400, None, 2, 0, (4, None)),
        (5_500, None, 3, 2, (550, None)),
        (0, None, 2, 0, (0, None)),
        (10**13 - 1, None, 0, 2, ((10**13 - 1) * 100, None)),
    ],
)
def test_rescale_price_keeps_whole_number(
    low: int, high: int | None, old_units: int, new_units: int, expected: tuple[int, int | None]
) -> None:
    assert (
        rescale_price(low, high, old_minor_units=old_units, new_minor_units=new_units) == expected
    )


@pytest.mark.parametrize(
    ("low", "high", "old_units", "new_units"),
    [
        (450, None, 2, 0),
        (5_000, 12_500, 3, 0),
        (5_505, None, 3, 2),
        (10**13, None, 0, 2),
        (1, 10**13, 0, 2),
        (10**12, None, 0, 3),
    ],
)
def test_rescale_price_refuses_fractions_and_limit(
    low: int, high: int | None, old_units: int, new_units: int
) -> None:
    with pytest.raises(InvalidPrice):
        rescale_price(low, high, old_minor_units=old_units, new_minor_units=new_units)


@given(
    st.integers(min_value=0, max_value=AMOUNT_LIMIT - 1),
    st.integers(min_value=0, max_value=AMOUNT_LIMIT - 1),
    st.sampled_from([0, 2, 3]),
)
def test_price_input_always_reads_back(first: int, second: int, minor_units: int) -> None:
    low, high = (first, second) if first <= second else (second, first)
    assert parse_price(
        price_input(low, None, minor_units=minor_units), minor_units=minor_units
    ) == (low, None)
    expected_high = None if low == high else high
    assert parse_price(
        price_input(low, expected_high, minor_units=minor_units), minor_units=minor_units
    ) == (low, expected_high)
