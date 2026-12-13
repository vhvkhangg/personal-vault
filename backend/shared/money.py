"""Exact conversion between decimal text and integer minor units."""

import re

AMOUNT_LIMIT = 10**15  # exclusive, in either direction
_AMOUNT = re.compile(r"(-?)([0-9]+)(?:\.([0-9]+))?")


class InvalidAmount(ValueError):
    """The text is not a decimal amount in this currency."""


class AmountOutOfRange(ValueError):
    """The magnitude reached the minor-unit limit."""


def parse_amount(text: str, *, minor_units: int) -> int:
    match = _AMOUNT.fullmatch(text.strip())
    if match is None:
        raise InvalidAmount
    sign, whole, fraction = match.groups(default="")
    if len(fraction) > minor_units:
        raise InvalidAmount
    value = 0
    # Stop as soon as the bound is reached, even for more digits than int() accepts.
    for digit in whole + fraction:
        value = value * 10 + int(digit)
        if value >= AMOUNT_LIMIT:
            raise AmountOutOfRange
    scale: int = 10 ** (minor_units - len(fraction))
    value *= scale
    if value >= AMOUNT_LIMIT:
        raise AmountOutOfRange
    return -value if sign else value


def format_amount(value: int, *, minor_units: int) -> str:
    if not minor_units:
        return str(value)
    whole, fraction = divmod(abs(value), 10**minor_units)
    sign = "-" if value < 0 else ""
    return f"{sign}{whole}.{fraction:0{minor_units}d}"


def display_amount(value: int, *, minor_units: int) -> str:
    """Display a balance with groups of three whole digits."""
    whole, point, fraction = format_amount(abs(value), minor_units=minor_units).partition(".")
    grouped = f"{int(whole):,}".replace(",", " ")
    sign = "-" if value < 0 else ""
    return f"{sign}{grouped}{point}{fraction}"
