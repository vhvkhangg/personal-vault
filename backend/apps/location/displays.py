from decimal import Decimal

from apps.location.models import COORDINATE_PLACES, Place, closed_name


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
