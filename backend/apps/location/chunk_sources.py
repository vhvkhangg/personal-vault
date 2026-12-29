"""The place's own metadata and review for the local chunk index."""

from uuid import UUID

from apps.assistant.entry_sources import EntryText
from apps.location.displays import address_text, place_price_text
from apps.location.models import Place
from shared import partial_date


def place_chunks(entry_id: UUID) -> EntryText | None:
    place = (
        Place.objects.select_related("ward", "province", "country", "currency")
        .filter(pk=entry_id)
        .first()
    )
    if place is None:
        return None
    return EntryText(
        (
            ("Loại", place.get_place_type_display()),
            ("Trạng thái", place.get_status_display()),
            ("Ghé gần nhất", partial_date.show(place.last_visited_on)),
            ("Địa chỉ", address_text(place)),
            ("Quốc gia", place.country.name_vi if place.country else ""),
            ("Giá", place_price_text(place)),
        ),
        place.review,
    )
