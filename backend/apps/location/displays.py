from apps.location.models import Place, closed_name


def address_text(place: Place) -> str:
    parts = [place.street]
    parts.extend(
        closed_name(unit.name, closed=unit.closed)
        for unit in (place.ward, place.province)
        if unit is not None
    )
    return ", ".join(filter(None, parts))


def coordinates_text(place: Place) -> str:
    if place.latitude is None or place.longitude is None:
        return ""
    return f"{place.latitude:.6f}, {place.longitude:.6f}"
