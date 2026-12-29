from datetime import UTC, datetime

from apps.location import selectors, services
from apps.location.models import Place
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from apps.vault.tests.factories import force_nsfw
from shared.privacy import PrivacyMode

T0 = datetime(2026, 12, 14, 9, 20, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def country_id(code: str) -> str:
    return str(
        next(country.pk for country in selectors.countries(mode=PUBLIC) if country.code == code)
    )


def currency_id(code: str) -> str:
    return str(
        next(currency.pk for currency in selectors.currencies(mode=PUBLIC) if currency.code == code)
    )


def make_place(
    name: str = "Phở Gió", *, now: datetime = T0, mode: PrivacyMode = PUBLIC, nsfw: bool = False,
    **fields: object,
) -> Place:  # fmt: skip
    """`nsfw` forces the mark on the row: no service gives it to a place."""
    place = services.create_place(
        mode=mode, now=now, names=[vault.NewName(name, NameLanguage.VI)], fields=fields
    )
    if nsfw:
        force_nsfw(place)
    return place
