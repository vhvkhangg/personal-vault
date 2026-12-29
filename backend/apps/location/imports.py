"""Validate and write one imported place at a time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from apps.location import selectors
from apps.location.models import Place, PlaceStatus, PlaceType
from apps.location.services import clean_place_fields, create_place, update_place
from apps.portability.entry_columns import (
    FAVORITE_COLUMN,
    NAME_COLUMNS,
    TAG_COLUMN,
    EntryValues,
    cell_text,
    check_entry_cells,
    read_int,
    read_label,
    read_reference,
    write_entry_extras,
)
from apps.portability.importers import CheckedRow, Column, ImportContext, Importer, RowError
from apps.portability.markdown import after_text
from apps.portability.parse import Cell
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode

# The column of each field of a place that `clean_place_fields` can refuse.
COLUMN_OF_FIELD = {
    "street": "Số nhà, đường",
    "ward": "Phường/xã",
    "province": "Tỉnh/thành",
    "coordinates": "Tọa độ",
    "price": "Giá",
    "last_visited_on": "Ghé gần nhất",
    "review": "Nhận xét",
}
TEXT_FIELDS = ("street", "coordinates", "last_visited_on", "review")
REFERENCE_FIELDS = ("ward", "province", "country", "currency")
PROVINCES_NAMED = 5


@dataclass(frozen=True)
class PlaceValues:
    entry: EntryValues
    fields: dict[str, object]
    rating: int | None


def _read_ward(
    cells: Mapping[str, Cell], errors: list[RowError], *, province_id: UUID | None
) -> UUID | None:
    text = cell_text(cells, "Phường/xã")
    if not text:
        return None
    wards = selectors.find_wards(text, province_id=province_id)
    if len(wards) == 1:
        return wards[0].pk
    if wards:
        names = list(dict.fromkeys(ward.province.name for ward in wards))
        shown = names[:PROVINCES_NAMED] + ["…"] * (len(names) > PROVINCES_NAMED)
        message = f"“{text}” có ở {', '.join(shown)}. Ghi thêm Tỉnh/thành."
    else:
        message = (
            f"không có “{text}” trong danh sách từ 01/07/2025. "
            "Để trống ô này và ghi cả địa chỉ vào Số nhà, đường."
        )
    errors.append(RowError("Phường/xã", f"Phường/xã: {message}"))
    return None


def _read_units(cells: Mapping[str, Cell], errors: list[RowError]) -> dict[str, object]:
    """The ward and the province; with a wrong province the ward cannot be judged."""
    province_id = None
    if text := cell_text(cells, "Tỉnh/thành"):
        province = selectors.find_province(text)
        if province is None:
            message = f"Tỉnh/thành: không có “{text}” trong 34 tỉnh, thành."
            errors.append(RowError("Tỉnh/thành", message))
            return {}
        province_id = province.pk
    ward_id = _read_ward(cells, errors, province_id=province_id)
    units = {"ward": ward_id, "province": province_id}
    return {field: unit for field, unit in units.items() if unit is not None}


def _read_price(
    cells: Mapping[str, Cell], errors: list[RowError], *, mode: PrivacyMode, context: ImportContext
) -> dict[str, object]:
    """Nothing without a price, nor with a wrong currency: that one says how a price is read."""
    currency_id = read_reference(
        cells, "Tiền tệ", vault_reads.ReferenceList.CURRENCY, errors, mode=mode, context=context
    )
    price = cell_text(cells, "Giá")
    if not price or (currency_id is None and cell_text(cells, "Tiền tệ")):
        return {}
    return {"price": price, "currency": currency_id}


def check(cells: Mapping[str, Cell], *, mode: PrivacyMode, context: ImportContext) -> CheckedRow:
    entry, errors = check_entry_cells(cells, mode=mode, context=context)
    rating = read_int(cells, "Điểm", errors, low=1, high=10)
    place_type = read_label(cells, "Loại", dict(PlaceType.choices), errors)
    status = read_label(cells, "Trạng thái", dict(PlaceStatus.choices), errors)
    address = _read_units(cells, errors)
    country_id = read_reference(
        cells, "Quốc gia", vault_reads.ReferenceList.COUNTRY, errors, mode=mode, context=context
    )
    if country_id is not None:
        address["country"] = country_id
    texts: dict[str, object] = {
        field: cell_text(cells, COLUMN_OF_FIELD[field]) for field in TEXT_FIELDS
    }
    # Each group is checked by itself, so one wrong cell does not hide the next.
    groups: list[dict[str, object]] = [
        address,
        _read_price(cells, errors, mode=mode, context=context),
        *({field: text} for field, text in texts.items() if text),
    ]
    fields: dict[str, object] = {"place_type": place_type or "", "status": status or ""}
    references = list(entry.tags)
    now = vault.clock.now()
    for group in filter(None, groups):
        try:
            clean = clean_place_fields(group, mode=mode, now=now, current=None)
        except vault_reads.VaultError as error:
            column = COLUMN_OF_FIELD.get(getattr(error, "field", ""))
            if column is None:  # no cell is wrong: a shipped list lacks Việt Nam or VND
                raise
            errors.append(RowError(column, f"{column}: {error.public_message}"))
            continue
        # With the ones the rules filled in: a ward's province, Việt Nam and VND.
        found = {
            field: ref
            for field in REFERENCE_FIELDS
            if isinstance(ref := clean[f"{field}_id"], UUID)
        }
        fields.update(group | found)
        references += found.values()
    return CheckedRow(PlaceValues(entry, fields, rating), errors, entry.names, tuple(references))


def write(values: object, *, mode: PrivacyMode, now: datetime, context: ImportContext) -> UUID:
    if not isinstance(values, PlaceValues):
        raise TypeError("expected validated place values")
    entry, status = values.entry, values.fields["status"]
    place = create_place(mode=mode, now=now, names=entry.new_names(), fields=values.fields)
    if status and place.status != status:
        # A date marks the place as visited; "Muốn đến" beside it (to go again) stays.
        update_place(place.pk, mode=mode, now=now, changes={"status": status})
    write_entry_extras(place.pk, entry, mode=mode, now=now)
    if values.rating is not None:
        vault.set_rating(place.pk, mode=mode, rating=values.rating, now=now)
    return place.id


IMPORTER = Importer(
    module="places",
    title="Địa điểm",
    noun="địa điểm",
    kind=Place.entry_kind(),
    columns=(
        replace(NAME_COLUMNS[0], how="Tên địa điểm", example="Phở Gió"),
        replace(NAME_COLUMNS[1], example="Pho Gio"),
        replace(TAG_COLUMN, example="Ẩm Thực"),
        Column("Điểm", False, False, "Số nguyên từ 1 đến 10", "8"),
        FAVORITE_COLUMN,
        Column("Loại", False, False, ", ".join(PlaceType.labels), "Quán ăn"),
        Column(
            "Trạng thái",
            False,
            False,
            "Muốn đến, Đã đến; để trống mà có ngày ghé là Đã đến",
            "Đã đến",
        ),
        Column(
            "Số nhà, đường",
            False,
            False,
            "Tối đa 200 ký tự; địa chỉ cũ có quận/huyện thì ghi cả vào đây",
            "12 Hoa Sữa",
        ),
        Column(
            "Phường/xã",
            False,
            False,
            "Tên trong danh sách từ 01/07/2025, có hoặc không có “Phường”, “Xã”, “Đặc khu”",
            "Bến Thành",
        ),
        Column(
            "Tỉnh/thành",
            False,
            False,
            "Tên một trong 34 tỉnh, thành, có hoặc không có “Tỉnh”, “Thành phố”, “TP”",
            "Hồ Chí Minh",
        ),
        Column(
            "Quốc gia",
            False,
            False,
            "Tên tiếng Việt, tiếng Anh hoặc mã; có phường/xã hoặc tỉnh/thành thì tự là Việt Nam",
            "Việt Nam",
        ),
        Column(
            "Tọa độ",
            False,
            False,
            "Vĩ độ, kinh độ, hoặc link dài của Google Maps",
            "10.772300, 106.698000",
        ),
        Column(
            "Giá",
            False,
            False,
            "Ví dụ: 45.000, 50.000 - 80.000, 50k-80k; 0 là miễn phí",
            "50.000 - 80.000",
        ),
        Column(
            "Tiền tệ",
            False,
            False,
            "Tên tiếng Việt, tiếng Anh hoặc mã; để trống là VND",
            "VND",
        ),
        Column(
            "Ghé gần nhất",
            False,
            False,
            "Ví dụ: 20/12/2026, 12/2026 hoặc 2026, không sau hôm nay",
            "20/12/2026",
        ),
        Column("Nhận xét", False, False, "Chữ, giữ xuống dòng", "Gọi tái nạm."),
    ),
    long_text="Nhận xét",
    keep_unknown=after_text,
    check=check,
    write=write,
)
