"""Pure place parsing, formatting and ordering (docs/modules/work-parts.md)."""

from __future__ import annotations

import unicodedata
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared.work_place import (
    PLACE_NUMBER_MAX,
    VOLUME_MAX,
    Place,
    PlaceKind,
    clean_place_number_text,
    format_decimal,
    place_order,
    read_place,
    show_episode,
    show_place,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", Place(0, PlaceKind.CHAPTER, Decimal("0"))),
        ("15", Place(0, PlaceKind.CHAPTER, Decimal("15"))),
        ("15.5", Place(0, PlaceKind.CHAPTER, Decimal("15.5"))),
        ("15.50", Place(0, PlaceKind.CHAPTER, Decimal("15.5"))),
        ("0.00", Place(0, PlaceKind.CHAPTER, Decimal("0"))),
        ("99999.99", Place(0, PlaceKind.CHAPTER, Decimal("99999.99"))),
        ("Chương 15", Place(0, PlaceKind.CHAPTER, Decimal("15"))),
        ("  chương   15.50 ", Place(0, PlaceKind.CHAPTER, Decimal("15.5"))),
        ("CHƯƠNG 0", Place(0, PlaceKind.CHAPTER, Decimal("0"))),
        ("Ngoại truyện 2", Place(0, PlaceKind.EXTRA, Decimal("2"))),
        ("  ngoại   TRUYỆN  2.50 ", Place(0, PlaceKind.EXTRA, Decimal("2.5"))),
        ("Extra 2", Place(0, PlaceKind.EXTRA, Decimal("2"))),
        ("EXTRA 0.25", Place(0, PlaceKind.EXTRA, Decimal("0.25"))),
        ("Quyển 3 chương 2", Place(3, PlaceKind.CHAPTER, Decimal("2"))),
        ("Quyển 3, chương 2", Place(3, PlaceKind.CHAPTER, Decimal("2"))),
        ("Quyển 3, 2", Place(3, PlaceKind.CHAPTER, Decimal("2"))),
        ("  quyển  3 ,  2.50 ", Place(3, PlaceKind.CHAPTER, Decimal("2.5"))),
        ("QUYỂN 1 CHƯƠNG 1", Place(1, PlaceKind.CHAPTER, Decimal("1"))),
        ("Quyển 500, chương 99999.99", Place(500, PlaceKind.CHAPTER, Decimal("99999.99"))),
        ("Quyển 3, ngoại truyện 1", Place(3, PlaceKind.EXTRA, Decimal("1"))),
        ("Quyển 3 ngoại truyện 1", Place(3, PlaceKind.EXTRA, Decimal("1"))),
        ("Quyển 3, extra 2", Place(3, PlaceKind.EXTRA, Decimal("2"))),
        ("Quyển 3 extra 2.50", Place(3, PlaceKind.EXTRA, Decimal("2.5"))),
    ],
)
def test_read_place_accepts_every_form_and_strips_trailing_zeros(
    text: str, expected: Place
) -> None:
    parsed = read_place(text)
    assert parsed == expected
    assert str(parsed.number) == str(expected.number)
    # Decomposed Unicode (NFD) reads the same as NFC.
    assert read_place(unicodedata.normalize("NFD", text)) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "abc",
        "-1",
        "-0",
        "Chương -1",
        "1.234",
        "1.230",
        "100000",
        "100000.00",
        "Quyển 0",
        "Quyển 0, chương 1",
        "Quyển 0, 1",
        "Quyển 501",
        "Quyển 501, chương 1",
        "Quyển 3",
        "Quyển 3,",
        "Quyển 3 2",
        "Chương",
        "Ngoại truyện",
        "Extra",
        "15.",
        ".5",
        "1e2",
        "Quyển 1.5, chương 1",
        "9" * 5000,
        ("0" * 5000) + "1",
        f"Quyển {'9' * 5000}, chương 1",
        f"Quyển {'0' * 5000}1, chương 1",
    ],
)
def test_read_place_refuses_unreadable_or_out_of_range_values(bad: str) -> None:
    with pytest.raises(ValueError, match=r"unreadable|out of range"):
        read_place(bad)


@pytest.mark.parametrize("bad", ["9" * 5000, ("0" * 5000) + "1"])
def test_clean_place_number_text_refuses_overlong_digits(bad: str) -> None:
    with pytest.raises(ValueError, match="unreadable"):
        clean_place_number_text(bad)


@pytest.mark.parametrize(
    ("place", "expected"),
    [
        (Place(0, PlaceKind.CHAPTER, Decimal("15.50")), "Chương 15.5"),
        (Place(0, PlaceKind.CHAPTER, Decimal("15.00")), "Chương 15"),
        (Place(0, PlaceKind.CHAPTER, Decimal("0")), "Chương 0"),
        (Place(0, PlaceKind.EXTRA, Decimal("2.00")), "Ngoại truyện 2"),
        (Place(3, PlaceKind.CHAPTER, Decimal("2")), "Quyển 3, chương 2"),
        (Place(3, PlaceKind.EXTRA, Decimal("1.50")), "Quyển 3, ngoại truyện 1.5"),
    ],
)
def test_show_place_formats_without_trailing_zeros(place: Place, expected: str) -> None:
    assert show_place(place) == expected


def test_show_episode_formats_season_and_number() -> None:
    assert show_episode(1, 3) == "Mùa 1 tập 3"
    assert show_episode(2, 12) == "Mùa 2 tập 12"


def test_place_validates_invariants() -> None:
    with pytest.raises(ValueError, match="group"):
        Place(-1, PlaceKind.CHAPTER, Decimal("1"))
    with pytest.raises(ValueError, match="group"):
        Place(VOLUME_MAX + 1, PlaceKind.CHAPTER, Decimal("1"))
    with pytest.raises(ValueError, match="out of range"):
        Place(0, PlaceKind.CHAPTER, Decimal("-1"))
    with pytest.raises(ValueError, match="out of range"):
        Place(0, PlaceKind.CHAPTER, PLACE_NUMBER_MAX + Decimal("0.01"))
    with pytest.raises(ValueError, match="decimal places"):
        Place(0, PlaceKind.CHAPTER, Decimal("1.234"))
    with pytest.raises(ValueError, match="finite Decimal"):
        Place(0, PlaceKind.CHAPTER, Decimal("NaN"))
    assert format_decimal(Decimal("15.50")) == "15.5"
    assert format_decimal(Decimal("10.00")) == "10"
    assert format_decimal(Decimal("-0.00")) == "0"
    assert format_decimal(Decimal("-10.500000")) == "-10.5"


def test_place_order_puts_volumeless_extras_last() -> None:
    places = [
        Place(0, PlaceKind.EXTRA, Decimal("1")),
        Place(2, PlaceKind.CHAPTER, Decimal("1")),
        Place(1, PlaceKind.EXTRA, Decimal("1")),
        Place(1, PlaceKind.CHAPTER, Decimal("15.5")),
        Place(1, PlaceKind.CHAPTER, Decimal("15")),
        Place(1, PlaceKind.CHAPTER, Decimal("16")),
        Place(0, PlaceKind.CHAPTER, Decimal("0")),
    ]
    assert sorted(places, key=place_order) == [
        Place(0, PlaceKind.CHAPTER, Decimal("0")),
        Place(1, PlaceKind.CHAPTER, Decimal("15")),
        Place(1, PlaceKind.CHAPTER, Decimal("15.5")),
        Place(1, PlaceKind.CHAPTER, Decimal("16")),
        Place(1, PlaceKind.EXTRA, Decimal("1")),
        Place(2, PlaceKind.CHAPTER, Decimal("1")),
        Place(0, PlaceKind.EXTRA, Decimal("1")),
    ]


@given(
    group=st.integers(min_value=0, max_value=VOLUME_MAX),
    kind=st.sampled_from(list(PlaceKind)),
    hundredths=st.integers(min_value=0, max_value=9_999_999),
)
def test_read_after_show_round_trips(group: int, kind: PlaceKind, hundredths: int) -> None:
    place = Place(group, kind, Decimal(hundredths) / Decimal(100))
    shown = show_place(place)
    assert read_place(shown) == place
    assert show_place(read_place(shown)) == shown
