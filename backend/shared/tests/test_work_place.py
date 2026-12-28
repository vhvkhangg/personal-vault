"""Pure place parsing, formatting and ordering (docs/modules/work-parts.md)."""

from __future__ import annotations

import unicodedata
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared.work_place import (
    FILM_NUMBER_MAX,
    FILM_RANGE,
    PLACE_NUMBER_MAX,
    STORY_RANGE,
    VOLUME_MAX,
    Place,
    PlaceKind,
    RangeEnd,
    RangeStyle,
    WorkRange,
    clean_place_number_text,
    clean_work_range,
    format_decimal,
    place_order,
    range_style,
    read_place,
    read_range,
    read_range_end,
    read_range_ends,
    show_episode,
    show_place,
    show_range,
    show_range_end,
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


# --- stage ranges (docs/modules/work-parts.md → Rules → Stages) --------------------------


def test_range_style_resolves_story_and_film_words() -> None:
    assert range_style("quyển", "chương") == STORY_RANGE
    assert range_style("mùa", "tập") == FILM_RANGE
    with pytest.raises(ValueError, match="unknown"):
        range_style("tập", "mùa")


@pytest.mark.parametrize(
    ("style", "first_text", "last_text", "expected", "shown_arrow", "shown_dash"),
    [
        (
            STORY_RANGE,
            "40",
            "62",
            WorkRange(RangeEnd(None, Decimal("40")), RangeEnd(None, Decimal("62"))),
            "chương 40 → 62",
            "chương 40 - 62",
        ),
        (
            STORY_RANGE,
            "Chương 40",
            "40",
            WorkRange(RangeEnd(None, Decimal("40")), RangeEnd(None, Decimal("40"))),
            "chương 40",
            "chương 40",
        ),
        (
            STORY_RANGE,
            "0",
            "15.50",
            WorkRange(RangeEnd(None, Decimal("0")), RangeEnd(None, Decimal("15.5"))),
            "chương 0 → 15.5",
            "chương 0 - 15.5",
        ),
        (
            STORY_RANGE,
            "Quyển 3 chương 2",
            "chương 8",
            WorkRange(RangeEnd(3, Decimal("2")), RangeEnd(3, Decimal("8"))),
            "quyển 3, chương 2 → 8",
            "quyển 3, chương 2 - 8",
        ),
        (
            STORY_RANGE,
            "Quyển 3, 2",
            "8",
            WorkRange(RangeEnd(3, Decimal("2")), RangeEnd(3, Decimal("8"))),
            "quyển 3, chương 2 → 8",
            "quyển 3, chương 2 - 8",
        ),
        (
            STORY_RANGE,
            "Quyển 3 chương 2",
            "Quyển 4 chương 1",
            WorkRange(RangeEnd(3, Decimal("2")), RangeEnd(4, Decimal("1"))),
            "quyển 3, chương 2 → quyển 4, chương 1",
            "quyển 3, chương 2 - quyển 4, chương 1",
        ),
        (
            STORY_RANGE,
            "Quyển 3",
            "Quyển 3",
            WorkRange(RangeEnd(3, None), RangeEnd(3, None)),
            "quyển 3",
            "quyển 3",
        ),
        (
            STORY_RANGE,
            "Quyển 3",
            "5",
            WorkRange(RangeEnd(3, None), RangeEnd(5, None)),
            "quyển 3 → 5",
            "quyển 3 - 5",
        ),
        (
            STORY_RANGE,
            "40",
            "Quyển 2 chương 1",
            WorkRange(RangeEnd(None, Decimal("40")), RangeEnd(2, Decimal("1"))),
            "chương 40 → quyển 2, chương 1",
            "chương 40 - quyển 2, chương 1",
        ),
        (
            FILM_RANGE,
            "4",
            "9",
            WorkRange(RangeEnd(1, Decimal("4")), RangeEnd(1, Decimal("9"))),
            "mùa 1, tập 4 → 9",
            "mùa 1, tập 4 - 9",
        ),
        (
            FILM_RANGE,
            "Mùa 1 tập 4",
            "Mùa 1 tập 4",
            WorkRange(RangeEnd(1, Decimal("4")), RangeEnd(1, Decimal("4"))),
            "mùa 1, tập 4",
            "mùa 1, tập 4",
        ),
        (
            FILM_RANGE,
            "Mùa 2 tập 4",
            "9",
            WorkRange(RangeEnd(2, Decimal("4")), RangeEnd(2, Decimal("9"))),
            "mùa 2, tập 4 → 9",
            "mùa 2, tập 4 - 9",
        ),
        (
            FILM_RANGE,
            "Mùa 2, tập 4",
            "tập 9",
            WorkRange(RangeEnd(2, Decimal("4")), RangeEnd(2, Decimal("9"))),
            "mùa 2, tập 4 → 9",
            "mùa 2, tập 4 - 9",
        ),
        (
            FILM_RANGE,
            "Mùa 1 tập 4",
            "Mùa 2 tập 1",
            WorkRange(RangeEnd(1, Decimal("4")), RangeEnd(2, Decimal("1"))),
            "mùa 1, tập 4 → mùa 2, tập 1",
            "mùa 1, tập 4 - mùa 2, tập 1",
        ),
        (
            FILM_RANGE,
            "Mùa 1",
            "Mùa 1",
            WorkRange(RangeEnd(1, None), RangeEnd(1, None)),
            "mùa 1",
            "mùa 1",
        ),
        (
            FILM_RANGE,
            "Mùa 1",
            "3",
            WorkRange(RangeEnd(1, None), RangeEnd(3, None)),
            "mùa 1 → 3",
            "mùa 1 - 3",
        ),
        (
            FILM_RANGE,
            f"Mùa {FILM_NUMBER_MAX} tập 1",
            str(FILM_NUMBER_MAX),
            WorkRange(
                RangeEnd(FILM_NUMBER_MAX, Decimal("1")),
                RangeEnd(FILM_NUMBER_MAX, Decimal(FILM_NUMBER_MAX)),
            ),
            f"mùa {FILM_NUMBER_MAX}, tập 1 → {FILM_NUMBER_MAX}",
            f"mùa {FILM_NUMBER_MAX}, tập 1 - {FILM_NUMBER_MAX}",
        ),
    ],
)
def test_range_ends_and_shown_forms_round_trip(
    style: RangeStyle,
    first_text: str,
    last_text: str,
    expected: WorkRange,
    shown_arrow: str,
    shown_dash: str,
) -> None:
    parsed = read_range_ends(first_text, last_text, style=style)
    assert parsed == expected
    assert (
        read_range_ends(
            unicodedata.normalize("NFD", first_text),
            unicodedata.normalize("NFD", last_text),
            style=style,
        )
        == expected
    )
    assert show_range(expected, style=style) == shown_arrow
    assert show_range(expected, style=style, separator=" - ") == shown_dash
    assert read_range(shown_arrow, style=style) == expected
    assert read_range(shown_dash, style=style) == expected
    assert (
        read_range_ends(
            show_range_end(expected.first, style=style),
            show_range_end(expected.last, style=style),
            style=style,
        )
        == expected
    )


def test_read_range_ends_empty_pair_returns_none_and_bare_film_end_is_season_one() -> None:
    assert read_range_ends("", "", style=STORY_RANGE) is None
    assert read_range_ends("   ", "\t", style=FILM_RANGE) is None
    assert read_range_end("4", style=FILM_RANGE) == RangeEnd(1, Decimal("4"))
    assert read_range_end("Tập 4", style=FILM_RANGE) == RangeEnd(1, Decimal("4"))


@pytest.mark.parametrize(
    ("style", "first_text", "last_text"),
    [
        # One end only
        (STORY_RANGE, "40", ""),
        (STORY_RANGE, "", "62"),
        (FILM_RANGE, "Mùa 1 tập 4", ""),
        (FILM_RANGE, "", "Mùa 1 tập 9"),
        # Number at one end only
        (STORY_RANGE, "Quyển 3", "Quyển 3 chương 8"),
        (STORY_RANGE, "Quyển 3", "chương 8"),
        (STORY_RANGE, "Quyển 3 chương 2", "Quyển 4"),
        (STORY_RANGE, "40", "Quyển 3"),
        (FILM_RANGE, "Mùa 1", "Mùa 1 tập 4"),
        (FILM_RANGE, "Mùa 1", "tập 4"),
        (FILM_RANGE, "Mùa 1 tập 4", "Mùa 2"),
        # Wrong way round
        (STORY_RANGE, "62", "40"),
        (STORY_RANGE, "Quyển 4 chương 1", "Quyển 3 chương 2"),
        (STORY_RANGE, "Quyển 3 chương 8", "2"),
        (STORY_RANGE, "Quyển 5", "3"),
        (STORY_RANGE, "Quyển 2 chương 40", "Chương 1"),
        (FILM_RANGE, "Mùa 1 tập 9", "4"),
        (FILM_RANGE, "Mùa 2 tập 1", "Mùa 1 tập 4"),
        (FILM_RANGE, "Mùa 3", "1"),
        # Side stories refused
        (STORY_RANGE, "Ngoại truyện 1", "Ngoại truyện 2"),
        (STORY_RANGE, "Extra 1", "Extra 2"),
        (STORY_RANGE, "Quyển 1 ngoại truyện 1", "Quyển 1 ngoại truyện 2"),
        (STORY_RANGE, "1", "Ngoại truyện 1"),
        # Out of bounds & non-whole film numbers
        (STORY_RANGE, "Quyển 501", "Quyển 501"),
        (STORY_RANGE, "Quyển 501 chương 1", "Quyển 501 chương 2"),
        (STORY_RANGE, "Quyển 0", "Quyển 1"),
        (STORY_RANGE, "Quyển 3", "5.5"),
        (STORY_RANGE, "1", "100000"),
        (FILM_RANGE, "0", "4"),
        (FILM_RANGE, "1", "0"),
        (FILM_RANGE, "Mùa 0 tập 1", "Mùa 0 tập 2"),
        (FILM_RANGE, "Mùa 1 tập 0", "Mùa 1 tập 2"),
        (FILM_RANGE, "Mùa 0", "Mùa 1"),
        (FILM_RANGE, "32768", "32768"),
        (FILM_RANGE, "Mùa 32768", "Mùa 32768"),
        (FILM_RANGE, "Mùa 1 tập 32768", "Mùa 1 tập 32768"),
        (FILM_RANGE, "1.5", "2"),
        (FILM_RANGE, "Mùa 1 tập 1.5", "Mùa 1 tập 2"),
        # Unreadable / wrong work words
        (STORY_RANGE, "abc", "def"),
        (STORY_RANGE, "Mùa 1 tập 4", "Mùa 1 tập 9"),
        (FILM_RANGE, "abc", "def"),
        (FILM_RANGE, "Quyển 1 chương 2", "Quyển 1 chương 4"),
        (STORY_RANGE, "-1", "5"),
        (FILM_RANGE, "-1", "5"),
    ],
)
def test_read_range_ends_refuses_invalid_inputs(
    style: RangeStyle, first_text: str, last_text: str
) -> None:
    with pytest.raises(
        ValueError, match=r"both|kind|order|after|unreadable|out of range|required|whole"
    ):
        read_range_ends(first_text, last_text, style=style)


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "abc", "chương 1 → ", "→ chương 1", "chương 1 → 2 → 3", "chương 62 → 40"],
)
def test_read_range_refuses_bad_strings(bad: str) -> None:
    with pytest.raises(ValueError, match=r"empty|unreadable|both|separators|after"):
        read_range(bad, style=STORY_RANGE)


def test_clean_work_range_refuses_both_null_end_zero_group_and_film_without_group() -> None:
    assert clean_work_range(None, None, style=STORY_RANGE) is None
    for style, first, last in (
        (STORY_RANGE, RangeEnd(None, None), RangeEnd(None, None)),
        (STORY_RANGE, RangeEnd(0, Decimal("1")), RangeEnd(0, Decimal("2"))),
        (STORY_RANGE, RangeEnd(None, Decimal("1")), None),
        (STORY_RANGE, None, RangeEnd(None, Decimal("1"))),
        (STORY_RANGE, RangeEnd(2, Decimal("1")), RangeEnd(None, Decimal("40"))),
        (FILM_RANGE, RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("2"))),
        (FILM_RANGE, RangeEnd(0, Decimal("1")), RangeEnd(0, Decimal("2"))),
        (FILM_RANGE, RangeEnd(1, Decimal("0")), RangeEnd(1, Decimal("2"))),
        (FILM_RANGE, RangeEnd(1, Decimal("1.5")), RangeEnd(1, Decimal("2"))),
        (FILM_RANGE, RangeEnd(1, Decimal("1")), RangeEnd(1, Decimal(FILM_NUMBER_MAX + 1))),
    ):
        with pytest.raises(ValueError, match=r"both|out of range|required|whole|after"):
            clean_work_range(first, last, style=style)


@st.composite
def _story_ranges(draw: st.DrawFn) -> WorkRange:
    whole = draw(st.booleans())
    if whole:
        g1 = draw(st.integers(min_value=1, max_value=VOLUME_MAX))
        g2 = draw(st.integers(min_value=g1, max_value=VOLUME_MAX))
        return WorkRange(RangeEnd(g1, None), RangeEnd(g2, None))
    g1 = draw(st.integers(min_value=0, max_value=VOLUME_MAX))
    g2 = draw(st.integers(min_value=g1, max_value=VOLUME_MAX))
    n1 = Decimal(draw(st.integers(min_value=0, max_value=9_999_999))) / Decimal(100)
    if g1 == g2:
        n2 = Decimal(draw(st.integers(min_value=int(n1 * 100), max_value=9_999_999))) / Decimal(100)
    else:
        n2 = Decimal(draw(st.integers(min_value=0, max_value=9_999_999))) / Decimal(100)
    first = RangeEnd(None if g1 == 0 else g1, Decimal(format_decimal(n1)))
    last = RangeEnd(None if g2 == 0 else g2, Decimal(format_decimal(n2)))
    return WorkRange(first, last)


@st.composite
def _film_ranges(draw: st.DrawFn) -> WorkRange:
    whole = draw(st.booleans())
    g1 = draw(st.integers(min_value=1, max_value=FILM_NUMBER_MAX))
    g2 = draw(st.integers(min_value=g1, max_value=FILM_NUMBER_MAX))
    if whole:
        return WorkRange(RangeEnd(g1, None), RangeEnd(g2, None))
    n1 = draw(st.integers(min_value=1, max_value=FILM_NUMBER_MAX))
    n2 = draw(st.integers(min_value=n1 if g1 == g2 else 1, max_value=FILM_NUMBER_MAX))
    return WorkRange(RangeEnd(g1, Decimal(n1)), RangeEnd(g2, Decimal(n2)))


@given(work_range=_story_ranges(), separator=st.sampled_from([" → ", " - "]))
def test_story_range_read_after_show_is_identity(work_range: WorkRange, separator: str) -> None:
    shown = show_range(work_range, style=STORY_RANGE, separator=separator)
    assert read_range(shown, style=STORY_RANGE) == work_range
    assert (
        show_range(read_range(shown, style=STORY_RANGE), style=STORY_RANGE, separator=separator)
        == shown
    )


@given(work_range=_film_ranges(), separator=st.sampled_from([" → ", " - "]))
def test_film_range_read_after_show_is_identity(work_range: WorkRange, separator: str) -> None:
    shown = show_range(work_range, style=FILM_RANGE, separator=separator)
    assert read_range(shown, style=FILM_RANGE) == work_range
    assert (
        show_range(read_range(shown, style=FILM_RANGE), style=FILM_RANGE, separator=separator)
        == shown
    )
