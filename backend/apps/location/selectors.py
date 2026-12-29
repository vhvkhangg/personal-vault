from __future__ import annotations

import math
from collections.abc import Sequence
from enum import IntEnum, StrEnum
from typing import Literal, NamedTuple, cast
from uuid import UUID

from django.db.models import Count, Q, QuerySet

from apps.location.admin_units import PREFIXES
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
from shared.geo import EARTH_RADIUS_M, Point, distance_m
from shared.privacy import PrivacyMode
from shared.text import normalize_name, vietnamese_sort_key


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


class NearbyRadius(IntEnum):
    """The distances, in kilometres, the page and the API offer."""

    KM_1 = 1
    KM_3 = 3
    KM_5 = 5
    KM_10 = 10
    KM_30 = 30


DEFAULT_RADIUS = NearbyRadius.KM_3
NEARBY_LIMIT = 100
_BOX_MARGIN = 0.00001  # degrees, about a metre: the rough box only has to be wide enough


class NearbyPlace(NamedTuple):
    place: Place
    metres: float


class Surroundings(NamedTuple):
    places: list[NearbyPlace]
    same_ward: list[Place]  # in the same ward, without coordinates to measure from


def _name_order(place: Place) -> tuple[object, UUID]:
    return vietnamese_sort_key(getattr(place, vault.PRIMARY_NAME, None) or ""), place.pk


def _rough_box(latitude: float, longitude: float, radius_m: float) -> Q:
    """A condition every point within the radius meets, so the database leaves the far ones
    out. The longitude is bounded only where the circle crosses neither a pole nor 180°."""
    angle = radius_m / EARTH_RADIUS_M
    up = math.degrees(angle) + _BOX_MARGIN
    box = Q(latitude__range=(latitude - up, latitude + up))
    if abs(latitude) + up >= 90:
        return box
    across = (
        math.degrees(math.asin(math.sin(angle) / math.cos(math.radians(latitude)))) + _BOX_MARGIN
    )
    if longitude - across <= -180 or longitude + across >= 180:
        return box
    return box & Q(longitude__range=(longitude - across, longitude + across))


def nearby(
    point: Point,
    *,
    mode: PrivacyMode,
    radius_km: int,
    place_type: str | None = None,
    status: str | None = None,
    exclude: UUID | None = None,
) -> list[NearbyPlace]:
    """The places within the radius of the point, nearest first, ties by name."""
    radius_m = radius_km * 1000
    rows = list_places(mode=mode, place_type=place_type, status=status).filter(
        _rough_box(float(point[0]), float(point[1]), radius_m)
    )
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    found = []
    for place in rows:
        if place.latitude is None or place.longitude is None:
            continue
        metres = distance_m(point, (place.latitude, place.longitude))
        if metres <= radius_m:
            found.append(NearbyPlace(place, metres))
    found.sort(key=lambda row: (row.metres, _name_order(row.place)))
    return found[:NEARBY_LIMIT]


def same_ward_without_coordinates(
    place: Place, *, mode: PrivacyMode, place_type: str | None, status: str | None
) -> list[Place]:
    if place.ward_id is None:
        return []
    rows = (
        list_places(mode=mode, place_type=place_type, status=status)
        .filter(ward_id=place.ward_id, latitude__isnull=True)
        .exclude(pk=place.pk)
    )
    return sorted(rows, key=_name_order)[:NEARBY_LIMIT]


def around_place(
    place: Place,
    *,
    mode: PrivacyMode,
    radius_km: int,
    place_type: str | None,
    status: str | None,
) -> Surroundings:
    """What is near a place: without coordinates nothing can be measured, the ward still can."""
    near: list[NearbyPlace] = []
    if place.latitude is not None and place.longitude is not None:
        near = nearby(
            (place.latitude, place.longitude),
            mode=mode,
            radius_km=radius_km,
            place_type=place_type,
            status=status,
            exclude=place.pk,
        )
    same_ward = same_ward_without_coordinates(
        place, mode=mode, place_type=place_type, status=status
    )
    return Surroundings(near, same_ward)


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


def find_wards(text: str, *, province_id: UUID | None = None) -> list[Ward]:
    """The open wards with this whole name, by their provinces' order. The prefix may be left
    out, but one that is typed has to be right."""
    key = normalize_name(text)
    names = [key, *(f"{normalize_name(prefix)} {key}" for prefix in PREFIXES)]
    wards = ward_choices(None).filter(normalized__in=names)
    if province_id is not None:
        wards = wards.filter(province_id=province_id)
    return list(wards.order_by("province__position", "position"))


def find_province(text: str) -> Province | None:
    """The open province with this whole name, its prefix written out, left out or "TP"."""
    key = normalize_name(text)
    if key.startswith("tp "):
        key = f"thành phố {key.removeprefix('tp ')}"
    return next(
        (
            province
            for province in list_provinces()
            if key in (normalize_name(province.name), normalize_name(province.short_name))
        ),
        None,
    )


def countries(*, mode: PrivacyMode) -> list[Country]:
    return cast("list[Country]", vault.list_reference(vault.ReferenceList.COUNTRY, mode=mode))


def get_country(country_id: UUID, *, mode: PrivacyMode) -> Country:
    return cast("Country", vault.get_reference(vault.ReferenceList.COUNTRY, country_id, mode=mode))


def vietnam_country_id(*, mode: PrivacyMode) -> UUID:
    return vault.get_reference_by_code(vault.ReferenceList.COUNTRY, VIETNAM_CODE, mode=mode).pk


def currencies(*, mode: PrivacyMode) -> list[Currency]:
    return cast("list[Currency]", vault.list_reference(vault.ReferenceList.CURRENCY, mode=mode))


def get_currency(currency_id: UUID, *, mode: PrivacyMode) -> Currency:
    return cast(
        "Currency", vault.get_reference(vault.ReferenceList.CURRENCY, currency_id, mode=mode)
    )


def vnd_currency(*, mode: PrivacyMode) -> Currency:
    return cast(
        "Currency",
        vault.get_reference_by_code(vault.ReferenceList.CURRENCY, VND_CODE, mode=mode),
    )
