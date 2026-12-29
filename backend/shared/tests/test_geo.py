import math
import time
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared.geo import distance_m, distance_text, link_coordinates

DEGREE_M = 6_371_008.8 * math.pi / 180
_LATITUDES = st.floats(min_value=-90, max_value=90)
_LONGITUDES = st.floats(min_value=-180, max_value=180)
_POINTS = st.tuples(_LATITUDES, _LONGITUDES)


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ((10.7723, 106.698), (10.7723, 106.698), 0),
        ((10, 106), (11, 106), DEGREE_M),
        ((0, 179.9), (0, -179.9), 0.2 * DEGREE_M),  # both sides of 180°
        ((90, 0), (90, 137), 0),  # the pole is one point, whatever the longitude
        ((89, 0), (89, 180), 2 * DEGREE_M),  # across the pole
        ((0, 0), (0, 180), 180 * DEGREE_M),
    ],
)
def test_known_distances(
    first: tuple[float, float], second: tuple[float, float], expected: float
) -> None:
    assert distance_m(first, second) == pytest.approx(expected, abs=0.5)


def test_distance_between_two_cities_is_within_half_a_percent() -> None:
    london = (Decimal("51.507400"), Decimal("-0.127800"))
    paris = (Decimal("48.856600"), Decimal("2.352200"))
    assert distance_m(london, paris) == pytest.approx(343_500, rel=0.005)


@given(_POINTS, _POINTS)
def test_distance_is_symmetric_and_never_fails_or_goes_negative(
    first: tuple[float, float], second: tuple[float, float]
) -> None:
    there = distance_m(first, second)
    assert there == pytest.approx(distance_m(second, first), abs=1e-6)
    assert 0 <= there <= 180 * DEGREE_M + 1


@given(_POINTS)
def test_distance_to_the_opposite_point_does_not_fail_for_rounding(
    point: tuple[float, float],
) -> None:
    latitude, longitude = point
    opposite = (-latitude, longitude - 180 if longitude > 0 else longitude + 180)
    assert distance_m(point, opposite) == pytest.approx(180 * DEGREE_M, abs=1)


@pytest.mark.parametrize(
    ("metres", "expected"),
    [
        (0, "0 m"),
        (4, "0 m"),
        (5, "10 m"),
        (344, "340 m"),
        (994, "990 m"),
        (995, "1,0 km"),
        (1_049, "1,0 km"),
        (1_050, "1,1 km"),
        (2_400, "2,4 km"),
        (30_000, "30,0 km"),
    ],
)
def test_distance_text(metres: float, expected: str) -> None:
    assert distance_text(metres) == expected


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (
            "https://www.google.com/maps/place/Quan/@10.1,106.1,17z/"
            "data=!3m1!4b1!4m6!3m5!1s0x1:0x2!8m2!3d10.7723!4d106.698!16s%2Fg%2F1",
            ("10.7723", "106.698"),
        ),
        (
            "https://www.google.com/maps/dir/x/data=!3d10.7723!4d106.698!1m1!3d10.77230!4d106.6980",
            ("10.7723", "106.698"),
        ),
        ("https://www.google.com/maps/place/x/data=!3d-33.8!4d-151.2", ("-33.8", "-151.2")),
        (
            "https://www.google.com/maps/search/?api=1&query=10.7723%2C106.698",
            ("10.7723", "106.698"),
        ),
        ("https://maps.google.com/?q=10.7723,106.698", ("10.7723", "106.698")),
        ("http://maps.google.com/maps?q=10.7723,+106.698&z=15", ("10.7723", "106.698")),
        ("HTTPS://maps.google.com/?q=10.7723%20106.698", ("10.7723", "106.698")),
        # the point of the place wins over what was searched for
        (
            "https://www.google.com/maps/x/data=!3d10.7723!4d106.698?q=11.0,107.0",
            ("10.7723", "106.698"),
        ),
        (
            "https://www.google.com/maps/place/x/data=%213d10.7723%214d106.698",
            ("10.7723", "106.698"),
        ),
        # a shared pin, opened on a computer: the point stands in the path
        (
            "https://www.google.com/maps/search/10.7723,+106.698?entry=tts",
            ("10.7723", "106.698"),
        ),
        (
            "https://www.google.com/maps/place/10.7723,106.698/@11.0,107.0,17z",
            ("10.7723", "106.698"),
        ),
        ("https://www.google.com/maps/place/-33.8%2C%20-151.2", ("-33.8", "-151.2")),
        (
            "https://www.google.com/maps/place/11.0,107.0/data=!3d10.7723!4d106.698",
            ("10.7723", "106.698"),
        ),
        ("https://www.google.com/maps/search/11.0,107.0?q=10.7723,106.698", ("10.7723", "106.698")),
    ],
)
def test_link_with_a_point(link: str, expected: tuple[str, str]) -> None:
    assert link_coordinates(link) == expected


@pytest.mark.parametrize(
    "link",
    [
        "https://www.google.com/maps?q=Phở Gió",
        "https://www.google.com/maps/@10.7723,106.698,17z",  # the centre of the map only
        "https://maps.app.goo.gl/AbCdEf123",
        "https://www.google.com/maps/x/data=!3d10.7723!4d106.698!3d10.8!4d106.7",
        "https://maps.google.com/?q=10.7723,106.698&q=11.0,107.0",
        "https://maps.google.com/?q=10.7723,106.698,17",
        "https://maps.google.com/?q=10.7723",
        # in a link, two whole numbers are words searched for, not a point
        "https://www.google.com/maps?q=7+11",
        "https://www.google.com/maps?q=7,11",
        "https://www.google.com/maps?q=10.7723,106",
        "https://www.google.com/maps/search/7+11",
        # nothing of a number may follow the point of a place
        "https://www.google.com/maps/x/data=!3d51.4779!4d5e-7",
        "https://www.google.com/maps/x/data=!3d51.4779!4d5.5E-7",
        "https://www.google.com/maps/x/data=!3d10.7723!4d106.698.5",
        "https://www.google.com/maps/place/Quan/@10.7723,106.698,17z",
        "https://www.google.com/maps/place/@10.7723,106.698",
        "https://www.google.com/maps/dir/10.7723,106.698/11.0,107.0",
        "https://www.google.com/maps/search/10.7723,106.698?q=11.0,107.0&query=12.0,108.0",
        "https://[broken?q=10.7723,106.698",
        "10.7723, 106.698",
        "maps.google.com/?q=10.7723,106.698",
        "",
    ],
)
def test_link_without_one_point(link: str) -> None:
    assert link_coordinates(link) is None


def test_a_very_long_link_is_refused_before_any_pattern_reads_it() -> None:
    link = "https://maps.google.com/" + "!3d1" * 25_000 + "?q=10.7723,106.698"
    started = time.perf_counter()
    assert link_coordinates(link) is None
    assert time.perf_counter() - started < 0.5
