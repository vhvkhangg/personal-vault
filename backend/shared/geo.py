"""Points on the Earth: distances between them and the point a map link names (no Django)."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from decimal import Decimal
from urllib.parse import parse_qs, unquote, unquote_plus, urlsplit

EARTH_RADIUS_M = 6_371_008.8  # the mean radius
MAX_COORDINATES_LENGTH = 2_000  # of typed coordinates or a link, checked before any pattern
_NUMBER = r"-?[0-9]+(?:\.[0-9]+)?"
_PAIR = re.compile(rf"\s*({_NUMBER})(?:\s*,\s*|\s+)({_NUMBER})\s*")
# Nothing of a number may follow, or "5e-7" would be read as 5.
_PLACE_POINT = re.compile(rf"!3d({_NUMBER})!4d({_NUMBER})(?![0-9.eE])")
_PATH_WORDS = re.compile(r"/maps/(?:search|place)/([^/]*)")

type Point = tuple[float | Decimal, float | Decimal]  # (latitude, longitude) in degrees


def distance_m(a: Point, b: Point) -> float:
    """Metres in a straight line over the Earth's surface (haversine)."""
    latitude_a, longitude_a = (math.radians(float(value)) for value in a)
    latitude_b, longitude_b = (math.radians(float(value)) for value in b)
    half_chord = (
        math.sin((latitude_b - latitude_a) / 2) ** 2
        + math.cos(latitude_a)
        * math.cos(latitude_b)
        * math.sin((longitude_b - longitude_a) / 2) ** 2
    )
    # Rounding can put the root just above 1 for opposite points.
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(half_chord)))


def distance_text(metres: float) -> str:
    """ "350 m" below 1 km (to 10 m), else "2,4 km"."""
    if metres < 995:  # from here the metres would round to 1000
        return f"{int(metres / 10 + 0.5) * 10} m"
    tenths = int(metres / 100 + 0.5)
    return f"{tenths // 10},{tenths % 10} km"


def is_link(text: str) -> bool:
    return text.lower().startswith(("http://", "https://"))


def number_pair(text: str) -> tuple[str, str] | None:
    """Two numbers with a comma or only a space between them, and nothing else."""
    match = _PAIR.fullmatch(text)
    return None if match is None else (match[1], match[2])


def _points_in_words(values: Iterable[str]) -> list[tuple[str, str]]:
    """The points among the searched words of a link. There two whole numbers ("7 11") are a
    name, so both numbers need a decimal point."""
    pairs = (number_pair(value) for value in values)
    return [pair for pair in pairs if pair and all("." in number for number in pair)]


def link_coordinates(text: str) -> tuple[str, str] | None:
    """The one point a long Google Maps link names: after `!3d…!4d…`, else in `query=` or
    `q=`, else in the path after `/maps/search/` or `/maps/place/`. None when there is none
    or more than one. The centre of the map (`@…`) is not the place, and nothing is opened."""
    if len(text) > MAX_COORDINATES_LENGTH or not is_link(text):
        return None
    points: list[tuple[str, str]] = _PLACE_POINT.findall(unquote(text))
    if not points:
        try:
            address = urlsplit(text)
        except ValueError:  # not an address at all
            return None
        query = parse_qs(address.query)
        points = _points_in_words(value for key in ("query", "q") for value in query.get(key, []))
        if not points and (words := _PATH_WORDS.search(address.path)):
            points = _points_in_words([unquote_plus(words[1])])
    if len({(Decimal(latitude), Decimal(longitude)) for latitude, longitude in points}) != 1:
        return None
    return points[0]
