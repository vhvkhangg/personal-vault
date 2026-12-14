"""The place's own address and review for the vault's private search index."""

from __future__ import annotations

from typing import TYPE_CHECKING

from apps.location.displays import address_text
from apps.location.models import Place

if TYPE_CHECKING:
    from apps.vault.models import Entry


def place_text(entry: Entry) -> tuple[str, ...]:
    place = Place.objects.select_related("ward", "province").filter(pk=entry.pk).first()
    return () if place is None else (address_text(place), place.review)
