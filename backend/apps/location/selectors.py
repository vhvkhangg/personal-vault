from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, cast
from uuid import UUID

from django.db.models import Q, QuerySet

from apps.location.displays import address_text as address_text
from apps.location.models import VIETNAM_CODE, Place, PlaceStatus, PlaceType, Province, Ward
from apps.vault import selectors as vault
from apps.vault.models import Country
from shared.privacy import PrivacyMode
from shared.text import normalize_name


class ProvinceNotFound(vault.NotFoundError):
    field = "province"


class WardNotFound(vault.NotFoundError):
    field = "ward"


def _place_rows() -> QuerySet[Place]:
    return Place.objects.select_related("ward", "province", "country")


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
