"""Pure parsing, formatting and ordering for work places (docs/modules/work-parts.md).

No models or Django imports: used by fiction, sync comparisons and old versions.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum

VOLUME_MAX = 500
PLACE_NUMBER_MIN = Decimal("0")
PLACE_NUMBER_MAX = Decimal("99999.99")

_NUMBER_RE = re.compile(r"^[0-9]{1,5}(?:\.[0-9]{1,2})?\Z")
_PLACE_RE = re.compile(
    r"^(?:"
    r"quyển\s+(?P<group>[0-9]{1,3})"
    r"(?:\s*,\s*(?:(?P<vkind1>chương|ngoại\s+truyện|extra)\s+)?|"
    r"\s+(?P<vkind2>chương|ngoại\s+truyện|extra)\s+)"
    r"|(?P<kind>chương|ngoại\s+truyện|extra)\s+"
    r")?(?P<number>[0-9]{1,5}(?:\.[0-9]{1,2})?)\Z"
)


class PlaceKind(StrEnum):
    CHAPTER = "chapter"
    EXTRA = "extra"


def format_decimal(value: Decimal) -> str:
    """Format a finite Decimal with no trailing fractional zeros and no scientific notation."""
    if not value.is_finite():
        return str(value)
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def clean_place_number(value: Decimal) -> Decimal:
    """Check that `value` is a finite decimal in 0..99999.99 with at most two decimal places,
    and drop trailing fractional zeros (15.50 -> 15.5, 15.00 -> 15)."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("place number must be a finite Decimal")
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -2:
        raise ValueError("place number may have at most two decimal places")
    if not PLACE_NUMBER_MIN <= value <= PLACE_NUMBER_MAX:
        raise ValueError("place number out of range")
    if exponent == 0:
        return value
    return Decimal(format_decimal(value))


def clean_place_number_text(text: str) -> Decimal:
    """Parse a chapter number like '12' or '15.5' (0..99999.99, at most two decimal places)."""
    if not isinstance(text, str):
        raise ValueError("place number text must be str")
    cleaned = unicodedata.normalize("NFC", text).strip()
    if not _NUMBER_RE.match(cleaned):
        raise ValueError("unreadable place number")
    try:
        return clean_place_number(Decimal(cleaned))
    except InvalidOperation:
        raise ValueError("unreadable place number") from None


@dataclass(frozen=True)
class Place:
    """One place in a work: group (volume, 0 = none), kind (chapter or extra), number."""

    group: int
    kind: PlaceKind
    number: Decimal

    def __post_init__(self) -> None:
        if type(self.group) is not int or not 0 <= self.group <= VOLUME_MAX:
            raise ValueError("group must be an int between 0 and 500")
        if not isinstance(self.kind, str):
            raise ValueError("kind must be a PlaceKind")
        object.__setattr__(self, "kind", PlaceKind(self.kind))
        object.__setattr__(self, "number", clean_place_number(self.number))


def _kind_of(word: str | None) -> PlaceKind:
    if word is None or word == "chương":
        return PlaceKind.CHAPTER
    return PlaceKind.EXTRA


def read_place(text: str) -> Place:
    """Parse any owner-typed place form of the spec (NFC, any case, spaces free)."""
    if not isinstance(text, str):
        raise ValueError("place text must be str")
    normalized = unicodedata.normalize("NFC", text).strip().casefold()
    match = _PLACE_RE.match(normalized)
    if match is None:
        raise ValueError("unreadable place")
    group_text = match.group("group")
    if group_text is not None:
        group = int(group_text)
        if not 1 <= group <= VOLUME_MAX:
            raise ValueError("volume out of range")
    else:
        group = 0
    word = match.group("vkind1") or match.group("vkind2") or match.group("kind")
    number = clean_place_number(Decimal(match.group("number")))
    return Place(group, _kind_of(word), number)


def show_place(place: Place) -> str:
    """Format a place as the owner reads it, with no trailing zeros."""
    number = format_decimal(place.number)
    if place.group == 0:
        if place.kind is PlaceKind.EXTRA:
            return f"Ngoại truyện {number}"
        return f"Chương {number}"
    if place.kind is PlaceKind.EXTRA:
        return f"Quyển {place.group}, ngoại truyện {number}"
    return f"Quyển {place.group}, chương {number}"


def show_episode(season: int, number: int) -> str:
    """Format an episode's place as the owner reads it ("Mùa 1 tập 3")."""
    return f"Mùa {season} tập {number}"


def place_order(place: Place) -> tuple[bool, int, bool, Decimal]:
    """Order: by volume, chapters by number then its side stories; volumeless side stories last."""
    volumeless_extra = place.group == 0 and place.kind is PlaceKind.EXTRA
    return (volumeless_extra, place.group, place.kind is PlaceKind.EXTRA, place.number)
