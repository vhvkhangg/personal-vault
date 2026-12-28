"""Pure parsing, formatting and ordering for work places (docs/modules/work-parts.md).

No models or Django imports: used by fiction, sync comparisons and old versions.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from functools import cache

VOLUME_MAX = 500
FILM_NUMBER_MAX = 32_767
PLACE_NUMBER_MIN = Decimal("0")
PLACE_NUMBER_MAX = Decimal("99999.99")

_INT_RE = re.compile(r"^[0-9]{1,5}\Z")
_NUMBER_RE = re.compile(r"^[0-9]{1,5}(?:\.[0-9]{1,2})?\Z")
_RANGE_SEP_RE = re.compile(r"\s*(?:→|-)\s*")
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


# --- stage ranges (docs/modules/work-parts.md → Rules → Stages) --------------------------


@dataclass(frozen=True)
class RangeStyle:
    """Words, limits and owner texts for one kind of work's stage ranges."""

    group_word: str
    part_word: str
    group_required: bool
    group_max: int
    number_min: Decimal
    number_max: Decimal
    whole_numbers: bool
    range_help: str
    range_error: str


STORY_RANGE = RangeStyle(
    group_word="quyển",
    part_word="chương",
    group_required=False,
    group_max=VOLUME_MAX,
    number_min=PLACE_NUMBER_MIN,
    number_max=PLACE_NUMBER_MAX,
    whole_numbers=False,
    range_help="Ví dụ: 40, Quyển 3 chương 2 hoặc Quyển 3. Để trống nếu không rõ.",
    range_error=(
        "Từ và Đến ghi như 40, Quyển 3 chương 2 hoặc Quyển 3; ghi cả hai, cùng một kiểu, "
        "chỗ đầu không sau chỗ cuối; hoặc để trống cả hai."
    ),
)
FILM_RANGE = RangeStyle(
    group_word="mùa",
    part_word="tập",
    group_required=True,
    group_max=FILM_NUMBER_MAX,
    number_min=Decimal("1"),
    number_max=Decimal(FILM_NUMBER_MAX),
    whole_numbers=True,
    range_help="Ví dụ: Mùa 1 tập 4 hoặc Mùa 1. Để trống nếu không rõ.",
    range_error=(
        "Từ và Đến ghi như Mùa 1 tập 4 hoặc Mùa 1; ghi cả hai, cùng một kiểu, "
        "chỗ đầu không sau chỗ cuối; hoặc để trống cả hai."
    ),
)
_STYLES: dict[tuple[str, str], RangeStyle] = {
    (STORY_RANGE.group_word, STORY_RANGE.part_word): STORY_RANGE,
    (FILM_RANGE.group_word, FILM_RANGE.part_word): FILM_RANGE,
}


def range_style(group_word: str, part_word: str) -> RangeStyle:
    """Resolve the range rules for a work's `(group_word, part_word)` class attributes."""
    style = _STYLES.get((group_word, part_word))
    if style is None:
        raise ValueError(f"unknown work range words: {group_word!r}, {part_word!r}")
    return style


@dataclass(frozen=True)
class RangeEnd:
    """One end of a stage range: `group` (volume/season, None = none), `number` (None = whole)."""

    group: int | None = None
    number: Decimal | None = None


@dataclass(frozen=True)
class WorkRange:
    """A validated inclusive stage range."""

    first: RangeEnd
    last: RangeEnd


@cache
def _end_patterns(
    group_word: str, part_word: str
) -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    gw = re.escape(group_word)
    pw = re.escape(part_word)
    part_only = re.compile(rf"^{pw}\s+(?P<number>[0-9]{{1,5}}(?:\.[0-9]{{1,2}})?)\Z")
    group_only = re.compile(rf"^{gw}\s+(?P<group>[0-9]{{1,5}})\Z")
    group_and_part = re.compile(
        rf"^{gw}\s+(?P<group>[0-9]{{1,5}})"
        rf"(?:\s*,\s*(?:{pw}\s+)?|\s+{pw}\s+)"
        rf"(?P<number>[0-9]{{1,5}}(?:\.[0-9]{{1,2}})?)\Z"
    )
    return part_only, group_only, group_and_part


def _parse_group(text: str, *, style: RangeStyle) -> int:
    if not _INT_RE.match(text):
        raise ValueError("unreadable group")
    value = int(text)
    if not 1 <= value <= style.group_max:
        raise ValueError("group out of range")
    return value


def _parse_end_number(text: str, *, style: RangeStyle) -> Decimal:
    if style.whole_numbers:
        if not _INT_RE.match(text):
            raise ValueError("unreadable film number")
        value = int(text)
        if not int(style.number_min) <= value <= int(style.number_max):
            raise ValueError("film number out of range")
        return Decimal(value)
    return clean_place_number_text(text)


def clean_range_end(end: RangeEnd, *, style: RangeStyle) -> RangeEnd:
    """Validate and normalise one structured `RangeEnd` for `style`."""
    if not isinstance(end, RangeEnd):
        raise ValueError("range end must be RangeEnd")
    group = end.group
    if group is not None:
        if type(group) is not int or not 1 <= group <= style.group_max:
            raise ValueError("group out of range")
    elif style.group_required or end.number is None:
        raise ValueError("group required")

    if end.number is None:
        return RangeEnd(group, None)

    number = clean_place_number(end.number)
    if style.whole_numbers and number != number.to_integral_value():
        raise ValueError("film number must be whole")
    if not style.number_min <= number <= style.number_max:
        raise ValueError("range number out of range")
    return RangeEnd(group, number)


def clean_work_range(
    first: RangeEnd | None, last: RangeEnd | None, *, style: RangeStyle
) -> WorkRange | None:
    """Validate both ends together: both or none, same kind (numbered or whole), in order."""
    if first is None and last is None:
        return None
    if first is None or last is None:
        raise ValueError("both ends or none")
    start = clean_range_end(first, style=style)
    end = clean_range_end(last, style=style)
    if (start.number is None) != (end.number is None):
        raise ValueError("ends must be of the same kind")
    start_group = 0 if start.group is None else start.group
    end_group = 0 if end.group is None else end.group
    if start.number is None:
        if start_group > end_group:
            raise ValueError("start after end")
    else:
        assert end.number is not None  # noqa: S101 - same kind checked above
        if (start_group, start.number) > (end_group, end.number):
            raise ValueError("start after end")
    return WorkRange(start, end)


def read_range_end(text: str, *, style: RangeStyle, after: RangeEnd | None = None) -> RangeEnd:
    """Parse one typed end of a stage range; when `after` is given, an omitted volume/season
    (and for a bare number, whole-group vs numbered) inherits from `after`."""
    if not isinstance(text, str):
        raise ValueError("range end text must be str")
    normalized = unicodedata.normalize("NFC", text).strip().casefold()
    if not normalized:
        raise ValueError("empty range end")

    part_only, group_only, group_and_part = _end_patterns(style.group_word, style.part_word)

    if match := group_and_part.match(normalized):
        return RangeEnd(
            _parse_group(match.group("group"), style=style),
            _parse_end_number(match.group("number"), style=style),
        )
    if match := group_only.match(normalized):
        return RangeEnd(_parse_group(match.group("group"), style=style), None)
    if match := part_only.match(normalized):
        number = _parse_end_number(match.group("number"), style=style)
        group = after.group if after is not None else (1 if style.group_required else None)
        return RangeEnd(group, number)
    if _NUMBER_RE.match(normalized):
        if after is not None:
            if after.number is None:
                return RangeEnd(_parse_group(normalized, style=style), None)
            return RangeEnd(after.group, _parse_end_number(normalized, style=style))
        group = 1 if style.group_required else None
        return RangeEnd(group, _parse_end_number(normalized, style=style))
    raise ValueError("unreadable range end")


def read_range_ends(first_text: str, last_text: str, *, style: RangeStyle) -> WorkRange | None:
    """Parse a pair of typed ends (admin boxes and shown ranges share this one rule)."""
    if not isinstance(first_text, str) or not isinstance(last_text, str):
        raise ValueError("range end text must be str")
    a = unicodedata.normalize("NFC", first_text).strip()
    b = unicodedata.normalize("NFC", last_text).strip()
    if not a and not b:
        return None
    if not a or not b:
        raise ValueError("both ends or none")
    first = read_range_end(a, style=style)
    last = read_range_end(b, style=style, after=first)
    return clean_work_range(first, last, style=style)


def read_range(text: str, *, style: RangeStyle) -> WorkRange:
    """Parse a shown range with ' → ', ' - ', or a single place."""
    if not isinstance(text, str):
        raise ValueError("range text must be str")
    cleaned = unicodedata.normalize("NFC", text).strip()
    if not cleaned:
        raise ValueError("empty range")
    parts = _RANGE_SEP_RE.split(cleaned)
    if len(parts) == 1:
        parsed = read_range_ends(parts[0], parts[0], style=style)
    elif len(parts) == 2:
        parsed = read_range_ends(parts[0], parts[1], style=style)
    else:
        raise ValueError("too many range separators")
    if parsed is None:
        raise ValueError("empty range")
    return parsed


def _show_lower_end(end: RangeEnd, *, style: RangeStyle) -> str:
    if end.number is None:
        return f"{style.group_word} {end.group}"
    number = format_decimal(end.number)
    if end.group is None:
        return f"{style.part_word} {number}"
    return f"{style.group_word} {end.group}, {style.part_word} {number}"


def show_range_end(end: RangeEnd, *, style: RangeStyle) -> str:
    """Format one end with an initial capital for pre-filling the Từ / Đến input boxes."""
    text = _show_lower_end(end, style=style)
    return text[:1].upper() + text[1:]


def show_range(work_range: WorkRange, *, style: RangeStyle, separator: str = " → ") -> str:
    """Format a stage range as the owner reads it (or with ' - ' for AI text)."""
    first, last = work_range.first, work_range.last
    if first.number is None:
        if first.group == last.group:
            return f"{style.group_word} {first.group}"
        return f"{style.group_word} {first.group}{separator}{last.group}"
    assert last.number is not None  # noqa: S101 - WorkRange keeps both ends numbered
    start_text = _show_lower_end(first, style=style)
    if first.group == last.group:
        if first.number == last.number:
            return start_text
        return f"{start_text}{separator}{format_decimal(last.number)}"
    return f"{start_text}{separator}{_show_lower_end(last, style=style)}"
