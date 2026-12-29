from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum
from typing import Literal, cast
from uuid import UUID

from django.db.models import Count, Q, QuerySet

from apps.location.displays import address_text as address_text
from apps.location.models import (
    VIETNAM_CODE,
    VND_CODE,
    Place,
    PlaceStatus,
    PlaceType,
    Province,
    Ward,
)
from apps.vault import selectors as vault
from apps.vault.models import Country, Currency
from shared.privacy import PrivacyMode
from shared.text import normalize_name


class PriceRange(StrEnum):
    FREE = "free"
    UNDER_50K = "under_50k"
    FROM_50K = "50k_100k"
    FROM_100K = "100k_200k"
    FROM_200K = "200k_500k"
    FROM_500K = "500k_up"


_PRICE_RANGES: tuple[tuple[PriceRange, str, Q], ...] = (
    (PriceRange.FREE, "Miễn phí", Q(price_low=0)),
    (PriceRange.UNDER_50K, "Dưới 50.000", Q(price_low__gt=0, price_low__lt=50_000)),
    (
        PriceRange.FROM_50K,
        "50.000 \u2013 dưới 100.000",
        Q(price_low__gte=50_000, price_low__lt=100_000),
    ),
    (
        PriceRange.FROM_100K,
        "100.000 \u2013 dưới 200.000",
        Q(price_low__gte=100_000, price_low__lt=200_000),
    ),
    (
        PriceRange.FROM_200K,
        "200.000 \u2013 dưới 500.000",
        Q(price_low__gte=200_000, price_low__lt=500_000),
    ),
    (PriceRange.FROM_500K, "Từ 500.000", Q(price_low__gte=500_000)),
)
_PRICE_RANGE_Q = {key.value: condition for key, _, condition in _PRICE_RANGES}


class ProvinceNotFound(vault.NotFoundError):
    field = "province"


class WardNotFound(vault.NotFoundError):
    field = "ward"


def _place_rows() -> QuerySet[Place]:
    return Place.objects.select_related("ward", "province", "country", "currency")


def list_places(
    *,
    mode: PrivacyMode,
    place_type: str | None = None,
    status: str | None = None,
    province_id: UUID | None = None,
    country_id: UUID | None = None,
    tag_ids: Sequence[UUID] = (),
    favorite: bool | None = None,
) -> QuerySet[Place]:
    filters = {
        "place_type": place_type, "status": status, "province_id": province_id,
        "country_id": country_id, "favorite": favorite,
    }  # fmt: skip
    places = _place_rows().filter(
        **{key: value for key, value in filters.items() if value is not None}
    )
    return vault.entry_rows(places, mode=mode, tag_ids=tag_ids).order_by(
        "-updated_at", "-created_at", "-id"
    )


def get_place(entry_id: UUID, *, mode: PrivacyMode) -> Place:
    place = vault.entry_rows(_place_rows().filter(pk=entry_id), mode=mode).first()
    if place is None:
        raise vault.EntryNotFound
    return place


def _visible_places(*, mode: PrivacyMode) -> QuerySet[Place]:
    return vault.visible(Place.objects.all(), mode=mode).order_by()


def place_provinces(*, mode: PrivacyMode) -> QuerySet[Province]:
    return province_rows().filter(pk__in=_visible_places(mode=mode).values("province_id"))


def place_countries(*, mode: PrivacyMode) -> list[Country]:
    ids = set(_visible_places(mode=mode).values_list("country_id", flat=True).distinct())
    return [country for country in countries(mode=mode) if country.pk in ids]


def place_choices(
    field: Literal["place_type", "status"], *, mode: PrivacyMode
) -> list[tuple[str, str]]:
    options = PlaceType.choices if field == "place_type" else PlaceStatus.choices
    used = set(_visible_places(mode=mode).values_list(field, flat=True).distinct())
    return [(key, str(label)) for key, label in options if key in used]


def place_price_ranges(*, mode: PrivacyMode) -> list[tuple[str, str]]:
    vnd = _visible_places(mode=mode).filter(currency__code=VND_CODE, price_low__isnull=False)
    counts = vnd.aggregate(
        **{key.value: Count("pk", filter=condition) for key, _, condition in _PRICE_RANGES}
    )
    return [(key.value, label) for key, label, _ in _PRICE_RANGES if counts[key.value]]


def filter_price_range(
    queryset: QuerySet[Place], value: str | None, *, mode: PrivacyMode
) -> QuerySet[Place]:
    visible = vault.visible(queryset, mode=mode)
    if value is None:
        return visible
    condition = _PRICE_RANGE_Q.get(value)
    if condition is None:
        return visible.none()
    return visible.filter(currency__code=VND_CODE).filter(condition)


def province_rows() -> QuerySet[Province]:
    return Province.objects.all()


def ward_rows() -> QuerySet[Ward]:
    return Ward.objects.select_related("province")


def province_choices(current: UUID | None) -> QuerySet[Province]:
    return province_rows().filter(Q(closed=False) | Q(pk=current))


def ward_choices(current: UUID | None) -> QuerySet[Ward]:
    return ward_rows().filter(Q(closed=False) | Q(pk=current))


def get_province(province_id: UUID) -> Province:
    province = province_rows().filter(pk=province_id).first()
    if province is None:
        raise ProvinceNotFound
    return province


def get_ward(ward_id: UUID) -> Ward:
    ward = ward_rows().filter(pk=ward_id).first()
    if ward is None:
        raise WardNotFound
    return ward


def list_provinces() -> QuerySet[Province]:
    return province_choices(None)


def province_wards(province_id: UUID) -> QuerySet[Ward]:
    if not list_provinces().filter(pk=province_id).exists():
        raise ProvinceNotFound
    return ward_choices(None).filter(province_id=province_id)


def search_wards(queryset: QuerySet[Ward], text: str) -> QuerySet[Ward]:
    return queryset.filter(normalized__contains=normalize_name(text)).order_by("position")


def search_provinces(queryset: QuerySet[Province], text: str) -> QuerySet[Province]:
    term = normalize_name(text)
    if not term:
        return queryset
    ids = [key for key, name in queryset.values_list("pk", "name") if term in normalize_name(name)]
    return queryset.filter(pk__in=ids)


def countries(*, mode: PrivacyMode) -> list[Country]:
    return cast("list[Country]", vault.list_reference(vault.ReferenceList.COUNTRY, mode=mode))


def get_country(country_id: UUID, *, mode: PrivacyMode) -> Country:
    return cast("Country", vault.get_reference(vault.ReferenceList.COUNTRY, country_id, mode=mode))


def vietnam_country_id(*, mode: PrivacyMode) -> UUID:
    for country in countries(mode=mode):
        if country.code == VIETNAM_CODE:
            return country.pk
    raise vault.ReferenceNotFound


def currencies(*, mode: PrivacyMode) -> list[Currency]:
    return cast("list[Currency]", vault.list_reference(vault.ReferenceList.CURRENCY, mode=mode))


def get_currency(currency_id: UUID, *, mode: PrivacyMode) -> Currency:
    return cast(
        "Currency", vault.get_reference(vault.ReferenceList.CURRENCY, currency_id, mode=mode)
    )


def vnd_currency(*, mode: PrivacyMode) -> Currency:
    for currency in currencies(mode=mode):
        if currency.code == VND_CODE:
            return currency
    raise vault.ReferenceNotFound
