"""Parse and format a place's price or price range (no Django)."""

from __future__ import annotations

import re

from shared.money import AMOUNT_LIMIT, AmountOutOfRange, InvalidAmount, parse_amount

MAX_PRICE_LENGTH = 60
_SPLIT = re.compile(r" *[-\u2013] *")
_WHOLE = re.compile(
    r"(?:[0-9]+"
    r"|[1-9][0-9]{0,2}(?:\.[0-9]{3})+"
    r"|[1-9][0-9]{0,2}(?:,[0-9]{3})+"
    r"|[1-9][0-9]{0,2}(?: [0-9]{3})+)"
)
_DECIMAL = re.compile(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?")


class InvalidPrice(ValueError):
    """The price text does not follow the currency's format or exceeds the limit."""


def _parse_one(token: str, *, minor_units: int, scaled: bool) -> int:
    pattern = _WHOLE if minor_units == 0 else _DECIMAL
    if pattern.fullmatch(token) is None:
        raise InvalidPrice
    normalized = (
        token.replace(".", "").replace(",", "").replace(" ", "")
        if minor_units == 0
        else token.replace(",", "")
    )
    try:
        value = parse_amount(normalized, minor_units=minor_units)
    except InvalidAmount, AmountOutOfRange:
        raise InvalidPrice from None
    if scaled:
        value *= 1000
        if value >= AMOUNT_LIMIT:
            raise InvalidPrice
    return value


def parse_price(text: str, *, minor_units: int) -> tuple[int, int | None] | None:
    """Turn typed price text into `(low, high)` in minor units, or `None` when empty."""
    if len(text) > MAX_PRICE_LENGTH:
        raise InvalidPrice
    cleaned = text.strip()
    if not cleaned:
        return None
    parts = _SPLIT.split(cleaned)
    if len(parts) > 2:
        raise InvalidPrice
    flags = [part.endswith(("k", "K")) for part in parts]
    if len(parts) == 2 and flags[0] != flags[1]:
        raise InvalidPrice
    scaled = flags[0]
    tokens = [part[:-1] if scaled else part for part in parts]
    numbers = [_parse_one(token, minor_units=minor_units, scaled=scaled) for token in tokens]
    if len(numbers) == 1:
        return numbers[0], None
    low, high = numbers
    if low > high:
        raise InvalidPrice
    return low, (None if low == high else high)


def _rescale_one(value: int, *, old_minor_units: int, new_minor_units: int) -> int:
    if new_minor_units >= old_minor_units:
        scaled: int = value * (10 ** (new_minor_units - old_minor_units))
        if scaled >= AMOUNT_LIMIT:
            raise InvalidPrice
        return scaled
    divisor: int = 10 ** (old_minor_units - new_minor_units)
    whole, remainder = divmod(value, divisor)
    if remainder:
        raise InvalidPrice
    return whole


def rescale_price(
    low: int, high: int | None, *, old_minor_units: int, new_minor_units: int
) -> tuple[int, int | None]:
    """Keep the same price number when moving to a currency with different minor units."""
    new_low = _rescale_one(low, old_minor_units=old_minor_units, new_minor_units=new_minor_units)
    new_high = (
        None
        if high is None
        else _rescale_one(high, old_minor_units=old_minor_units, new_minor_units=new_minor_units)
    )
    return new_low, new_high


def _format_number(value: int, *, minor_units: int) -> str:
    if minor_units == 0:
        return f"{value:,}".replace(",", ".")
    whole, fraction = divmod(value, 10**minor_units)
    return f"{whole:,}.{fraction:0{minor_units}d}"


def price_text(low: int, high: int | None, *, minor_units: int, code: str) -> str:
    """Format a stored price for the owner (e.g. '50.000 - 80.000 VND' with en-dash)."""
    if low == 0 and high is None:
        return "Miễn phí"
    first = _format_number(low, minor_units=minor_units)
    if high is None:
        return f"{first} {code}"
    return f"{first} \u2013 {_format_number(high, minor_units=minor_units)} {code}"


def price_input(low: int, high: int | None, *, minor_units: int) -> str:
    """Format a stored price for an input box so `parse_price` reads it back unchanged."""
    first = _format_number(low, minor_units=minor_units)
    if high is None:
        return first
    return f"{first} - {_format_number(high, minor_units=minor_units)}"
