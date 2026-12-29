from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.location import selectors
from apps.location.admin_units import apply_units, read_units
from apps.location.models import (
    COORDINATES_MESSAGE,
    LATITUDE_MAX,
    LONGITUDE_MAX,
    PRICE_MESSAGE,
    REVIEW_MAX,
    STREET_MAX,
    VIETNAM_CODE,
    WARD_PROVINCE_HELP,
    Place,
    PlaceStatus,
    PlaceType,
    Province,
    Ward,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared import partial_date
from shared import price as shared_price
from shared.geo import MAX_COORDINATES_LENGTH, is_link, link_coordinates, number_pair
from shared.privacy import PrivacyMode
from shared.text import clean_multiline

PLACE_FIELDS = (
    "place_type",
    "status",
    "last_visited_on",
    "street",
    "ward",
    "province",
    "country",
    "coordinates",
    "price",
    "currency",
    "review",
)
_PRECISION = Decimal("0.000001")


class StreetTooLong(vault_reads.VaultError):
    field = "street"
    public_message = "Số nhà, đường dài quá 200 ký tự."


class ReviewTooLong(vault_reads.VaultError):
    field = "review"
    public_message = "Nhận xét dài quá 20 000 ký tự."


class InvalidCoordinates(vault_reads.VaultError):
    field = "coordinates"
    public_message = COORDINATES_MESSAGE


class LinkWithoutPoint(vault_reads.VaultError):
    field = "coordinates"
    public_message = (
        "Link này không chứa tọa độ. Mở nó trên máy tính, nhấp chuột phải vào đúng điểm rồi "
        "chép dòng số đầu tiên."
    )


class InvalidPrice(vault_reads.VaultError):
    field = "price"
    public_message = PRICE_MESSAGE


class InvalidVisitDate(vault_reads.VaultError):
    field = "last_visited_on"
    public_message = partial_date.INVALID_DATE_MESSAGE


class WardNotInProvince(vault_reads.VaultError):
    field = "ward"
    public_message = "Phường/xã này không thuộc tỉnh/thành đã chọn."

    def __init__(self, ward: Ward) -> None:
        self.public_message = (
            f"Phường/xã này thuộc {ward.province.name}, không thuộc tỉnh/thành đã chọn. "
            f"{WARD_PROVINCE_HELP}"
        )
        super().__init__(self.public_message)


class VietnamOnly(vault_reads.VaultError):
    public_message = (
        "Phường/xã và tỉnh/thành chỉ dùng cho địa điểm ở Việt Nam. "
        "Ở nước khác, ghi cả địa chỉ vào ô Số nhà, đường."
    )

    def __init__(self, field: str) -> None:
        self.field = field
        super().__init__(self.public_message)


class UnitClosed(vault_reads.VaultError):
    public_message = "Phường/xã hoặc tỉnh/thành này đã sáp nhập; hãy chọn đơn vị mới."

    def __init__(self, field: str) -> None:
        self.field = field
        super().__init__(self.public_message)


class InvalidPlace(vault_reads.VaultError):
    public_message = "Không sửa được trường này của địa điểm."

    def __init__(self, field: str | None = None) -> None:
        self.field = field
        super().__init__(self.public_message)


def parse_coordinates(text: object) -> tuple[Decimal, Decimal] | None:
    """Two typed numbers or a long Google Maps link; None for an empty box."""
    if not isinstance(text, str) or len(text) > MAX_COORDINATES_LENGTH:
        raise InvalidCoordinates
    text = text.strip()
    if not text:
        return None
    if is_link(text):
        pair = link_coordinates(text)
        if pair is None:
            raise LinkWithoutPoint
    else:
        pair = number_pair(text)
        if pair is None:
            raise InvalidCoordinates
    latitude, longitude = Decimal(pair[0]), Decimal(pair[1])
    if latitude.copy_abs() > LATITUDE_MAX or longitude.copy_abs() > LONGITUDE_MAX:
        raise InvalidCoordinates
    return (
        latitude.quantize(_PRECISION, rounding=ROUND_HALF_UP),
        longitude.quantize(_PRECISION, rounding=ROUND_HALF_UP),
    )


def _reference_id(value: object, error: type[vault_reads.NotFoundError]) -> UUID | None:
    if value is None or isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise error
    try:
        return UUID(value)
    except ValueError as invalid:
        raise error from invalid


def _address_fields(
    fields: Mapping[str, object], *, mode: PrivacyMode, current: Place | None
) -> dict[str, UUID | None]:
    current_province_id = current.province_id if current is not None else None
    ward_id = _reference_id(
        fields.get("ward", current.ward_id if current else None), selectors.WardNotFound
    )
    province_id = _reference_id(
        fields.get("province", current_province_id), selectors.ProvinceNotFound
    )
    country_id = _reference_id(
        fields.get("country", current.country_id if current else None),
        vault_reads.ReferenceNotFound,
    )
    ward = selectors.get_ward(ward_id) if ward_id is not None else None
    province = selectors.get_province(province_id) if province_id is not None else None
    country = selectors.get_country(country_id, mode=mode) if country_id is not None else None
    if ward is not None:
        if (
            province_id is not None
            and province_id != current_province_id
            and province_id != ward.province_id
        ):
            raise WardNotInProvince(ward)
        province = ward.province
        if ward.closed and (current is None or current.ward_id != ward.pk):
            raise UnitClosed("ward")
    if province is not None:
        if province.closed and province.pk != current_province_id:
            raise UnitClosed("province")
        if country is None:
            country_id = selectors.vietnam_country_id(mode=mode)
        elif country.code != VIETNAM_CODE:
            raise VietnamOnly("ward" if ward is not None else "province")
    return {
        "ward_id": ward.pk if ward is not None else None,
        "province_id": province.pk if province is not None else None,
        "country_id": country_id,
    }


def _clean_visit_date(value: object, *, today: date) -> str:
    if not isinstance(value, str):
        raise InvalidVisitDate
    try:
        stored = partial_date.parse(value)
    except ValueError:
        raise InvalidVisitDate from None
    if stored and partial_date.first_day(stored) > today:
        raise InvalidVisitDate
    return stored


def _price_fields(
    fields: Mapping[str, object], *, mode: PrivacyMode, current: Place | None
) -> dict[str, object]:
    has_price = "price" in fields
    has_currency = "currency" in fields
    if not has_price and not has_currency:
        if current is None:
            return {"price_low": None, "price_high": None, "currency_id": None}
        return {
            "price_low": current.price_low,
            "price_high": current.price_high,
            "currency_id": current.currency_id,
        }

    if has_currency:
        currency_id = _reference_id(fields["currency"], vault_reads.ReferenceNotFound)
        currency = (
            selectors.get_currency(currency_id, mode=mode)
            if currency_id is not None
            else selectors.vnd_currency(mode=mode)
        )
    elif current is not None and current.currency_id is not None:
        currency = selectors.get_currency(current.currency_id, mode=mode)
    else:
        currency = selectors.vnd_currency(mode=mode)

    if not has_price:
        if current is None or current.price_low is None or current.currency_id is None:
            return {"price_low": None, "price_high": None, "currency_id": None}
        old_currency = selectors.get_currency(current.currency_id, mode=mode)
        try:
            low, high = shared_price.rescale_price(
                current.price_low,
                current.price_high,
                old_minor_units=old_currency.minor_units,
                new_minor_units=currency.minor_units,
            )
        except shared_price.InvalidPrice:
            raise InvalidPrice from None
        return {"price_low": low, "price_high": high, "currency_id": currency.pk}

    raw_price = fields["price"]
    if not isinstance(raw_price, str):
        raise InvalidPrice
    try:
        parsed = shared_price.parse_price(raw_price, minor_units=currency.minor_units)
    except shared_price.InvalidPrice:
        raise InvalidPrice from None
    if parsed is None:
        return {"price_low": None, "price_high": None, "currency_id": None}
    low, high = parsed
    return {"price_low": low, "price_high": high, "currency_id": currency.pk}


def clean_place_fields(
    fields: Mapping[str, object], *, mode: PrivacyMode, now: datetime, current: Place | None
) -> dict[str, object]:
    if set(fields).difference(PLACE_FIELDS):
        raise InvalidPlace
    clean: dict[str, object] = {}
    for field, choices in (("place_type", PlaceType.values), ("status", PlaceStatus.values)):
        value = fields.get(field, getattr(current, field, ""))
        if value != "" and value not in choices:
            raise InvalidPlace(field)
        clean[field] = value

    current_visit = current.last_visited_on if current is not None else ""
    if "last_visited_on" in fields:
        last_visited_on = _clean_visit_date(
            fields["last_visited_on"], today=timezone.localdate(now)
        )
    else:
        last_visited_on = current_visit
    if last_visited_on and last_visited_on != current_visit:
        clean["status"] = PlaceStatus.VISITED

    street = fields.get("street", current.street if current else "")
    if not isinstance(street, str):
        raise StreetTooLong
    street = " ".join(unicodedata.normalize("NFC", street).split())
    if len(street) > STREET_MAX:
        raise StreetTooLong
    review = fields.get("review", current.review if current else "")
    if not isinstance(review, str):
        raise ReviewTooLong
    review = clean_multiline(review)
    if len(review) > REVIEW_MAX:
        raise ReviewTooLong

    if "coordinates" in fields:
        latitude, longitude = parse_coordinates(fields["coordinates"]) or (None, None)
    else:
        latitude, longitude = (current.latitude, current.longitude) if current else (None, None)
    clean.update(
        last_visited_on=last_visited_on,
        street=street,
        review=review,
        latitude=latitude,
        longitude=longitude,
    )
    clean.update(_address_fields(fields, mode=mode, current=current))
    clean.update(_price_fields(fields, mode=mode, current=current))
    return clean


@transaction.atomic
def create_place(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    fields: Mapping[str, object],
) -> Place:
    values = clean_place_fields(fields, mode=mode, now=now, current=None)
    # `nsfw` is named for mypy: `values` is typed `object` and could otherwise fill it.
    entry_id = vault.create_named_entry(
        Place, mode=mode, now=now, names=names, nsfw=False, **values
    )
    return selectors.get_place(entry_id, mode=mode)


@transaction.atomic
def update_place(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Place:
    place = selectors.get_place(entry_id, mode=mode)
    values = clean_place_fields(changes, mode=mode, now=now, current=place)
    changed = {key: value for key, value in values.items() if getattr(place, key) != value}
    if changed:
        for key, value in changed.items():
            setattr(place, key, value)
        vault.save_with_stamp(place, now=now, fields=changed)
        return selectors.get_place(entry_id, mode=mode)
    return place


def load_admin_units() -> None:
    apply_units(Province, Ward, read_units())
