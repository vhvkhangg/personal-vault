from decimal import Decimal

from apps.location.models import COORDINATE_PLACES, Place, closed_name
from shared.price import price_input, price_text


def address_text(place: Place) -> str:
    parts = [place.street]
    parts.extend(
        closed_name(unit.name, closed=unit.closed)
        for unit in (place.ward, place.province)
        if unit is not None
    )
    return ", ".join(filter(None, parts))


def format_coordinate(value: Decimal) -> str:
    return f"{value:.{COORDINATE_PLACES}f}"


def coordinates_text(place: Place) -> str:
    if place.latitude is None or place.longitude is None:
        return ""
    return f"{format_coordinate(place.latitude)}, {format_coordinate(place.longitude)}"


def place_price_text(place: Place) -> str:
    if place.price_low is None or place.currency is None:
        return ""
    return price_text(
        place.price_low,
        place.price_high,
        minor_units=place.currency.minor_units,
        code=place.currency.code,
    )


def place_price_input(place: Place) -> str:
    if place.price_low is None or place.currency is None:
        return ""
    return price_input(
        place.price_low,
        place.price_high,
        minor_units=place.currency.minor_units,
    )
