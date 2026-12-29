"""Places from a file: units, prices, dates and errors, through preview and write."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from decimal import Decimal
from time import perf_counter
from typing import Any
from unicodedata import normalize

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from hypothesis import given, settings
from hypothesis import strategies as st
from pytest_django import DjangoAssertNumQueries

from apps.fiction.tests.factories import make_fiction
from apps.location import selectors, services
from apps.location.admin_units import read_units
from apps.location.models import Place, PlaceStatus, PlaceType, Province, Ward
from apps.location.tests.factories import PUBLIC, country_id, currency_id, make_place
from apps.portability.exporters import EXPORTERS
from apps.portability.importers import IMPORTERS
from apps.portability.parse import FileError, FileKind, Upload, UploadFile
from apps.portability.selectors import Preview, RowStatus, preview_import
from apps.portability.services import (
    ImportHasErrors,
    ImportResult,
    PreviewChanged,
    RowWriteFailed,
    run_import,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Currency, NameLanguage, SyncChange, Tag, TagGroup
from shared import partial_date
from shared.text import normalize_name
from tests.helpers import make_owner_client

pytestmark = pytest.mark.django_db
URL = "/admin/import/places/"
HEADINGS = (
    "Tên", "Tên khác", "Tag", "Điểm", "Yêu thích", "Loại", "Trạng thái", "Số nhà, đường",
    "Phường/xã", "Tỉnh/thành", "Quốc gia", "Tọa độ", "Giá", "Tiền tệ", "Ghé gần nhất", "Nhận xét",
)  # fmt: skip
FULL = {
    "Tên": "Phở Gió",
    "Tên khác": "Pho Gio; Quán Gió",
    "Tag": "Ẩm Thực",
    "Điểm": "8",
    "Yêu thích": "✓",
    "Loại": "Quán ăn",
    "Trạng thái": "Đã đến",
    "Số nhà, đường": "12 Hoa Sữa",
    "Phường/xã": "Bến Thành",
    "Tỉnh/thành": "Hồ Chí Minh",
    "Quốc gia": "Việt Nam",
    "Tọa độ": "10.772300, 106.698000",
    "Giá": "50.000 - 80.000",
    "Tiền tệ": "VND",
    "Ghé gần nhất": "12/05/2025",
    "Nhận xét": "Gọi tái nạm.\nNước trong.",
}
NOT_IN_LIST = "trong danh sách từ 01/07/2025. Để trống ô này và ghi cả địa chỉ vào Số nhà, đường."
PRICE_ERROR = "Giá: Giá ghi như 45.000 hoặc 50.000 - 80.000, số nhỏ đứng trước."


def food_tag() -> Tag:
    """The tag of the example row: an import never makes one."""
    if found := vault_reads.find_tags("Ẩm Thực", mode=PUBLIC):
        return found[0]
    return vault.create_tag(TagGroup.objects.get(name="Chủ đề").pk, mode=PUBLIC, name="Ẩm Thực")


def csv_file(*rows: dict[str, str], headings: tuple[str, ...] = HEADINGS) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, headings, restval="")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def json_file(*rows: dict[str, Any]) -> bytes:
    return json.dumps(rows, ensure_ascii=False).encode()


def markdown_file(row: dict[str, str]) -> bytes:
    fields = [
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in row.items()
        if key not in ("Tên", "Nhận xét")
    ]
    return "\n".join(("---", *fields, "---", f"# {row['Tên']}", "", row["Nhận xét"])).encode()


def as_upload(data: bytes, kind: FileKind = FileKind.JSON) -> Upload:
    return Upload(kind, (UploadFile(f"test.{kind}", data),))


def preview(*rows: dict[str, Any]) -> Preview:
    return preview_import("places", mode=PUBLIC, upload=as_upload(json_file(*rows)))


def write(upload: Upload, *, fingerprint: str = "") -> ImportResult:
    """Every row of the file, as after "Xem trước" and "Nhập"."""
    seen = preview_import("places", mode=PUBLIC, upload=upload)
    return run_import(
        "places",
        mode=PUBLIC,
        now=vault.clock.now(),
        upload=upload,
        chosen={row.number for row in seen.rows},
        fingerprint=fingerprint or seen.fingerprint,
    )


def imported(**cells: Any) -> Place:
    """The one place a row with these cells gives."""
    write(as_upload(json_file({"Tên": "Quán thử", **cells})))
    return selectors.list_places(mode=PUBLIC).get()


def errors(**cells: Any) -> list[tuple[str | None, str]]:
    [row] = preview({"Tên": "Quán thử", **cells}).rows
    return [(error.column, error.message) for error in row.errors]


# --- a whole row ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(FileKind))
def test_a_full_row_gives_a_place_with_every_field(kind: FileKind) -> None:
    food_tag()
    data = {
        FileKind.CSV: lambda: csv_file(FULL),
        FileKind.JSON: lambda: json_file(FULL),
        FileKind.MARKDOWN: lambda: markdown_file(FULL),
    }[kind]()
    assert write(as_upload(data, kind)).message == "Đã nhập 1 địa điểm."
    place = selectors.list_places(mode=PUBLIC).get()
    assert getattr(place, vault_reads.PRIMARY_NAME) == "Phở Gió"
    names = set(place.names.values_list("text", flat=True))
    assert names == {"Phở Gió", "Pho Gio", "Quán Gió"}
    tags = vault_reads.tags_by_entry(selectors.list_places(mode=PUBLIC), mode=PUBLIC)
    assert tags[place.pk] == ["Ẩm Thực"]
    assert (place.rating, place.favorite, place.nsfw) == (8, True, False)
    assert (place.place_type, place.status) == (PlaceType.FOOD, PlaceStatus.VISITED)
    assert (place.street, place.last_visited_on) == ("12 Hoa Sữa", "2025-05-12")
    assert place.ward is not None
    assert place.province is not None
    assert place.country is not None
    assert place.currency is not None
    assert place.ward.name == "Phường Bến Thành"
    assert place.province.name == "Thành phố Hồ Chí Minh"
    assert (place.country.code, place.currency.code) == ("VN", "VND")
    assert (place.latitude, place.longitude) == (Decimal("10.772300"), Decimal("106.698000"))
    assert (place.price_low, place.price_high) == (50_000, 80_000)
    assert place.review == "Gọi tái nạm.\nNước trong."


def test_a_row_with_only_a_name_gives_an_empty_place() -> None:
    place = imported()
    assert (place.place_type, place.status, place.street, place.review) == ("", "", "", "")
    assert (place.ward, place.province, place.country, place.currency) == (None,) * 4
    assert (place.latitude, place.price_low, place.rating) == (None, None, None)
    assert (place.last_visited_on, place.favorite) == ("", False)


def test_the_page_links_a_template_that_takes_its_own_example() -> None:
    food_tag()
    owner = make_owner_client()
    assert f'href="{URL}">Nhập từ file' in owner.get("/admin/").content.decode()
    page = owner.get(URL).content.decode()
    assert "Nhập Địa điểm từ file" in page
    template = owner.get(f"{URL}template.csv").content
    [headings] = csv.reader(io.StringIO(template.decode("utf-8-sig"), newline=""))
    assert tuple(headings) == HEADINGS
    out = io.StringIO(newline="")
    csv.writer(out).writerow([column.example for column in IMPORTERS.get("places").columns])
    filled = SimpleUploadedFile("places.csv", template + out.getvalue().encode())
    shown = owner.post(URL, {"action": "preview", "file": filled})
    assert "1 dòng mới · 0 đã có · 0 có thể trùng · 0 lỗi." in shown.content.decode()
    done = owner.post(
        URL,
        {"action": "import", "fingerprint": shown.context["preview"].fingerprint, "chosen": [2]},
    )
    assert "Đã nhập 1 địa điểm." in done.content.decode()
    place = selectors.list_places(mode=PUBLIC).get()
    assert getattr(place, vault_reads.PRIMARY_NAME) == "Phở Gió"
    assert selectors.address_text(place) == ("12 Hoa Sữa, Phường Bến Thành, Thành phố Hồ Chí Minh")
    assert (place.price_low, place.price_high, place.rating) == (50_000, 80_000, 8)
    assert place.last_visited_on == "2026-12-20"


# --- wards and provinces ----------------------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        "Bến Thành",
        "Phường Bến Thành",
        "  phường   BẾN thành ",
        normalize("NFD", "Phường Bến Thành"),
    ],
)
def test_a_ward_alone_brings_its_province_and_viet_nam(typed: str) -> None:
    place = imported(**{"Phường/xã": typed})
    assert place.ward is not None
    assert place.ward.name == "Phường Bến Thành"
    assert place.province_id == place.ward.province_id
    assert place.country is not None
    assert place.country.code == "VN"


@pytest.mark.parametrize(
    "typed",
    [
        "Hồ Chí Minh",
        "Thành phố Hồ Chí Minh",
        "TP. Hồ Chí Minh",
        "TP Hồ Chí Minh",
        "tp.hồ chí minh",
        normalize("NFD", "thành PHỐ  hồ chí minh"),
    ],
)
def test_a_province_is_found_with_and_without_its_prefix(typed: str) -> None:
    place = imported(**{"Tỉnh/thành": typed})
    assert place.province is not None
    assert (place.province.name, place.ward) == ("Thành phố Hồ Chí Minh", None)


@pytest.mark.parametrize("typed", ["Xã Bến Thành", "Phường Phường Bến Thành", "Ben Thanh", "-"])
def test_an_unknown_ward_or_a_wrong_prefix_is_an_error(typed: str) -> None:
    assert errors(**{"Phường/xã": typed}) == [
        ("Phường/xã", f"Phường/xã: không có “{typed}” {NOT_IN_LIST}")
    ]


@pytest.mark.parametrize("typed", ["Tỉnh Hồ Chí Minh", "Thành phố Lâm Đồng", "TP", "Sài Gòn"])
def test_a_wrong_province_is_its_own_error_only(typed: str) -> None:
    message = f"Tỉnh/thành: không có “{typed}” trong 34 tỉnh, thành."
    for ward in ("", "Bến Thành", "Không Có"):
        assert errors(**{"Phường/xã": ward, "Tỉnh/thành": typed}) == [("Tỉnh/thành", message)]


def test_a_ward_outside_the_given_province_is_unknown_there() -> None:
    assert errors(**{"Phường/xã": "Bến Thành", "Tỉnh/thành": "Lâm Đồng"}) == [
        ("Phường/xã", f"Phường/xã: không có “Bến Thành” {NOT_IN_LIST}")
    ]


def _provinces_of(short_name: str) -> list[Province]:
    wards = Ward.objects.filter(short_name=short_name).order_by("province__position")
    return [ward.province for ward in wards.select_related("province")]


def _shared_names() -> dict[str, int]:
    counts: dict[str, set[str]] = {}
    for ward in read_units()["wards"]:
        short = ward["name"].removeprefix("Phường ").removeprefix("Xã ")
        counts.setdefault(short, set()).add(ward["province"])
    return {name: len(provinces) for name, provinces in counts.items()}


def test_a_ward_name_of_two_provinces_needs_the_province() -> None:
    name = next(name for name, count in _shared_names().items() if count == 2)
    first, second = _provinces_of(name)
    assert errors(**{"Phường/xã": name}) == [
        (
            "Phường/xã",
            f"Phường/xã: “{name}” có ở {first.name}, {second.name}. Ghi thêm Tỉnh/thành.",
        )
    ]
    for province in (first, second):
        with transaction.atomic():
            place = imported(**{"Phường/xã": name, "Tỉnh/thành": province.short_name})
            assert place.ward is not None
            assert (place.ward.short_name, place.province_id) == (name, province.pk)
            transaction.set_rollback(True)


def test_a_ward_name_of_many_provinces_names_the_first_five() -> None:
    name = next(name for name, count in _shared_names().items() if count > 5)
    names = ", ".join(province.name for province in _provinces_of(name)[:5])
    [(column, message)] = errors(**{"Phường/xã": name})
    assert column == "Phường/xã"
    assert message == f"Phường/xã: “{name}” có ở {names}, …. Ghi thêm Tỉnh/thành."


def test_a_closed_unit_is_not_found() -> None:
    Ward.objects.filter(name="Phường Bến Thành").update(closed=True)
    Province.objects.filter(short_name="Lâm Đồng").update(closed=True)
    # The second name of each is how the export writes a merged unit.
    for ward in ("Bến Thành", "Phường Bến Thành (đã sáp nhập)"):
        assert errors(**{"Phường/xã": ward}) == [
            ("Phường/xã", f"Phường/xã: không có “{ward}” {NOT_IN_LIST}")
        ]
    for province in ("Lâm Đồng", "Tỉnh Lâm Đồng (đã sáp nhập)"):
        assert errors(**{"Tỉnh/thành": province}) == [
            ("Tỉnh/thành", f"Tỉnh/thành: không có “{province}” trong 34 tỉnh, thành.")
        ]


def test_inside_one_province_every_short_name_finds_exactly_its_ward() -> None:
    provinces = {province.pk: province for province in Province.objects.all()}
    for province in provinces.values():
        assert selectors.find_province(province.short_name) == province
        assert selectors.find_province(province.name) == province
    wards = list(Ward.objects.all())
    assert len(wards) == 3321
    wrong = [
        ward.pk
        for ward in wards
        if [found.pk for found in selectors.find_wards(
            ward.short_name, province_id=ward.province_id
        )] != [ward.pk]
    ]  # fmt: skip
    assert wrong == []


@pytest.mark.parametrize(
    ("cells", "column"),
    [
        ({"Phường/xã": "Bến Thành"}, "Phường/xã"),
        ({"Tỉnh/thành": "Lâm Đồng"}, "Tỉnh/thành"),
    ],
)
def test_a_unit_with_another_country_is_an_error_at_its_column(
    cells: dict[str, str], column: str
) -> None:
    assert errors(**cells, **{"Quốc gia": "Nhật Bản"}) == [
        (column, f"{column}: {services.VietnamOnly.public_message}")
    ]


def test_a_place_abroad_keeps_its_whole_address_in_the_street() -> None:
    place = imported(**{"Số nhà, đường": "1-22-7 Jinnan, Shibuya, Tokyo", "Quốc gia": "JP"})
    assert place.street == "1-22-7 Jinnan, Shibuya, Tokyo"
    assert str(place.country_id) == country_id("JP")


# --- status and date --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "visited", "expected"),
    [
        ("", "05/2025", PlaceStatus.VISITED),
        ("Muốn đến", "05/2025", PlaceStatus.WANT),
        ("Đã đến", "", PlaceStatus.VISITED),
        ("Muốn đến", "", PlaceStatus.WANT),
        ("", "", ""),
    ],
)
def test_the_status_follows_the_date_only_when_the_file_gives_none(
    status: str, visited: str, expected: str
) -> None:
    place = imported(**{"Trạng thái": status, "Ghé gần nhất": visited})
    assert (place.status, place.last_visited_on) == (expected, "2025-05" if visited else "")


# --- wrong cells --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "typed", "message"),
    [
        (
            "Loại",
            "Nhà hàng",
            "“Nhà hàng” không có trong danh sách: Quán ăn, Quán nước, Chỗ ở, Tham quan, "
            "Thiên nhiên, Mua sắm, Vui chơi, Khác.",
        ),
        ("Trạng thái", "Đã đọc", "“Đã đọc” không có trong danh sách: Muốn đến, Đã đến."),
        ("Điểm", "11", "cần là số nguyên từ 1 đến 10 (đang là “11”)."),
        ("Yêu thích", "rất", "ghi ✓ nếu có, để trống nếu không (đang là “rất”)."),
        ("Quốc gia", "Xứ Lạ", "không tìm thấy “Xứ Lạ” trong danh sách."),
        ("Tiền tệ", "Vàng", "không tìm thấy “Vàng” trong danh sách."),
        ("Số nhà, đường", "a" * 201, services.StreetTooLong.public_message),
        ("Tọa độ", "10.7723", services.InvalidCoordinates.public_message),
        ("Tọa độ", "https://maps.app.goo.gl/abc", services.LinkWithoutPoint.public_message),
        ("Giá", "năm chục", services.InvalidPrice.public_message),
        ("Ghé gần nhất", "31/02/2025", partial_date.INVALID_DATE_MESSAGE),
        ("Ghé gần nhất", "2999", partial_date.INVALID_DATE_MESSAGE),
        ("Nhận xét", "a" * 20_001, services.ReviewTooLong.public_message),
    ],
)
def test_a_wrong_cell_has_its_message_at_its_column(column: str, typed: str, message: str) -> None:
    assert errors(**{column: typed}) == [(column, f"{column}: {message}")]


def test_every_wrong_cell_of_a_row_is_shown_at_once() -> None:
    found = errors(**{"Loại": "Nhà hàng", "Phường/xã": "Không Có", "Giá": "80-50"})
    assert [column for column, _ in found] == ["Loại", "Phường/xã", "Giá"]


def test_a_long_map_link_gives_the_coordinates() -> None:
    link = (
        "https://www.google.com/maps/place/Qu%C3%A1n/@10.1,106.1,17z/data=!3m1!4b1!4m6!3m5"
        "!8m2!3d10.7723!4d106.698"
    )
    place = imported(**{"Tọa độ": link})
    assert (place.latitude, place.longitude) == (Decimal("10.7723"), Decimal("106.698"))


@pytest.mark.parametrize("column", [heading for heading in HEADINGS if heading != "Yêu thích"])
def test_a_huge_cell_is_an_error_at_once(column: str) -> None:
    typed = "a1 " * 33_334
    start = perf_counter()
    [row] = preview({"Tên": "Quán thử", column: typed}).rows
    assert perf_counter() - start < 5
    assert [error.column for error in row.errors] == [column]


# --- price ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "currency", "expected"),
    [
        ("50k-80k", "", (50_000, 80_000, "VND")),
        ("4.50", "USD", (450, None, "USD")),
        ("0", "", (0, None, "VND")),
    ],
)
def test_a_price_takes_its_currency_or_vnd(
    price: str, currency: str, expected: tuple[int, int | None, str]
) -> None:
    place = imported(**{"Giá": price, "Tiền tệ": currency})
    low, high, code = expected
    assert (place.price_low, place.price_high) == (low, high)
    assert str(place.currency_id) == currency_id(code)


def test_a_price_with_cents_and_no_currency_is_an_error() -> None:
    assert errors(**{"Giá": "4.50"}) == [("Giá", PRICE_ERROR)]


def test_a_price_is_not_judged_by_a_currency_the_app_does_not_know() -> None:
    assert [column for column, _ in errors(**{"Giá": "4.50", "Tiền tệ": "Vàng"})] == ["Tiền tệ"]


def test_a_currency_without_a_price_keeps_nothing() -> None:
    place = imported(**{"Tiền tệ": "USD"})
    assert (place.price_low, place.price_high, place.currency_id) == (None, None, None)


# --- the same place, and changes between preview and write -----------------------------------


def test_a_place_already_here_is_not_ticked() -> None:
    existing = make_place("Phở Gió")
    [row, other] = preview({"Tên": "phở gió"}, {"Tên": "Quán Mới"}).rows
    assert (row.status, row.ticked) == (RowStatus.EXISTS, False)
    assert [match.entry_id for match in row.matches] == [existing.pk]
    assert (other.status, other.ticked) == (RowStatus.NEW, True)


def test_the_same_name_twice_in_a_file_is_an_error() -> None:
    rows = preview({"Tên": "Quán Mộc"}, {"Tên": "quán mộc"}).rows
    assert [[error.message for error in row.errors] for row in rows] == [
        [],
        ["Tên: trùng với mục 1."],
    ]


@pytest.mark.parametrize("gone", ["tag", "currency"])
def test_a_tag_or_currency_deleted_after_the_preview_writes_nothing(gone: str) -> None:
    group = vault.create_group(mode=PUBLIC, name="Nhóm thử")
    tag = vault.create_tag(group.pk, mode=PUBLIC, name="Nhãn Thử")
    upload = as_upload(
        json_file({"Tên": "Quán", "Tag": "Nhãn Thử", "Giá": "4.50", "Tiền tệ": "USD"})
    )
    seen = preview_import("places", mode=PUBLIC, upload=upload)
    assert seen.error_count == 0
    if gone == "tag":
        vault.delete_tag(tag.pk, mode=PUBLIC)
    else:
        Currency.objects.get(code="USD").delete()
    with pytest.raises(PreviewChanged, match="Dữ liệu đã đổi"):
        write(upload, fingerprint=seen.fingerprint)
    assert not Place.objects.exists()


def test_a_name_that_means_another_unit_after_the_preview_writes_nothing() -> None:
    upload = as_upload(json_file({"Tên": "Quán", "Phường/xã": "Bến Thành"}))
    seen = preview_import("places", mode=PUBLIC, upload=upload)
    Ward.objects.filter(name="Phường Bến Thành").update(closed=True)
    other = Ward.objects.filter(closed=False)[0]
    Ward.objects.filter(pk=other.pk).update(normalized="phường bến thành")
    with pytest.raises(PreviewChanged):
        write(upload, fingerprint=seen.fingerprint)
    assert not Place.objects.exists()


def test_one_wrong_row_or_a_late_failure_writes_none() -> None:
    before = SyncChange.objects.count()
    with pytest.raises(ImportHasErrors):
        write(as_upload(json_file({"Tên": "Quán A"}, {"Tên": "Quán B", "Giá": "x"})))
    today = vault.clock.now().date().isoformat()
    late = as_upload(json_file({"Tên": "Quán A"}, {"Tên": "Quán B", "Ghé gần nhất": today}))
    seen = preview_import("places", mode=PUBLIC, upload=late)
    assert seen.error_count == 0
    with pytest.raises(RowWriteFailed) as caught:
        run_import(
            "places",
            mode=PUBLIC,
            now=datetime(2026, 1, 1, tzinfo=UTC),  # at the write the date is still to come
            upload=late,
            chosen={1, 2},
            fingerprint=seen.fingerprint,
        )
    assert [len(row.errors) for row in caught.value.preview.rows] == [0, 1]
    assert not Place.objects.exists()
    assert SyncChange.objects.count() == before


# --- the export comes back --------------------------------------------------------------------

_WORDS = st.text("aăbcđêôơư AZ09'(),.-", min_size=1, max_size=20).map(str.strip)
_NAMES = st.lists(
    _WORDS.filter(lambda word: any(char.isalnum() for char in word)),
    min_size=1,
    max_size=3,
    unique_by=normalize_name,
)


@st.composite
def _place_fields(draw: st.DrawFn) -> dict[str, Any]:
    price, currency = draw(
        st.sampled_from(
            [("", None), ("0", "VND"), ("45.000", "VND"), ("50.000 - 80.000", "VND"),
             ("1,250.50", "USD"), ("5.000 - 12.000", "KWD")]
        )
    )  # fmt: skip
    point = draw(
        st.none()
        | st.tuples(
            st.integers(-90_000_000, 90_000_000), st.integers(-180_000_000, 180_000_000)
        ).map(lambda pair: ", ".join(f"{Decimal(value).scaleb(-6):f}" for value in pair))
    )
    return {
        "place_type": draw(st.sampled_from(["", *PlaceType.values])),
        "status": draw(st.sampled_from(["", *PlaceStatus.values])),
        "last_visited_on": draw(st.sampled_from(["", "2019", "05/2025", "29/02/2024"])),
        "street": draw(st.just("") | _WORDS),
        "unit": draw(st.sampled_from(["", "ward", "province", "abroad"])),
        "row": draw(st.integers(0, 33)),
        "coordinates": point or "",
        "price": price,
        "currency": currency,
        "review": draw(st.sampled_from(["", "Một dòng.", 'Hai\ndòng, "có" dấu; | và \\'])),
        "rating": draw(st.none() | st.integers(1, 10)),
        "favorite": draw(st.booleans()),
        "tagged": draw(st.booleans()),
        "names": draw(_NAMES),
    }


def _make(drawn: dict[str, Any]) -> None:
    fields = dict(drawn)
    names, rating = fields.pop("names"), fields.pop("rating")
    favorite, tagged = fields.pop("favorite"), fields.pop("tagged")
    unit, row, status = fields.pop("unit"), fields.pop("row"), fields["status"]
    if unit == "ward":
        fields["ward"] = Ward.objects.order_by("code")[row * 97].pk
    elif unit == "province":
        fields["province"] = Province.objects.order_by("code")[row].pk
    elif unit == "abroad":
        fields["country"] = country_id("JP")
    fields["currency"] = currency_id(fields["currency"]) if fields["currency"] else None
    now = vault.clock.now()
    place = services.create_place(
        mode=PUBLIC,
        now=now,
        names=[vault.NewName(name, NameLanguage.OTHER) for name in names],
        fields=fields,
    )
    if status:  # "Muốn đến" may stand beside a date
        services.update_place(place.pk, mode=PUBLIC, now=now, changes={"status": status})
    vault.set_rating(place.pk, mode=PUBLIC, rating=rating, now=now)
    vault.set_favorite(place.pk, mode=PUBLIC, favorite=favorite, now=now)
    if tagged:
        vault.tag_entry(place.pk, food_tag().pk, mode=PUBLIC, now=now)


def _exported() -> list[dict[str, str]]:
    exporter = EXPORTERS.get("places")
    return [
        dict(zip(exporter.columns, row.cells, strict=True)) for row in exporter.rows(mode=PUBLIC)
    ]


@settings(max_examples=40, deadline=None)
@given(drawn=_place_fields())
def test_an_exported_place_comes_back_the_same(drawn: dict[str, Any]) -> None:
    food_tag()
    with transaction.atomic():
        _make(drawn)
        [before] = _exported()
        transaction.set_rollback(True)
    assert not Place.objects.exists()
    with transaction.atomic():
        cells = {heading: before[heading] for heading in HEADINGS}
        write(as_upload(csv_file(cells), FileKind.CSV))
        [after] = _exported()
        transaction.set_rollback(True)
    for shown in (before, after):
        shown.pop("Cập nhật")
    assert after == before


# --- cost and privacy ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filled", "whole_lists"),
    [({"Quốc gia": "VN", "Tiền tệ": "VND"}, 2), ({}, 0)],
    ids=["filled", "empty"],
)
def test_rows_with_wards_cost_a_few_queries_each(
    filled: dict[str, str],
    whole_lists: int,
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    rows = [
        {"Tên": f"Quán số {number}", "Phường/xã": "Bến Thành", "Tỉnh/thành": "TP. Hồ Chí Minh",
         "Giá": "45.000", **filled}
        for number in range(20)
    ]  # fmt: skip
    with django_assert_max_num_queries(20 * 10 + 10) as queries:
        seen = preview(*rows)
    assert seen.error_count == 0
    # A typed name is looked up in a list read once a file; an empty cell reads no list.
    read = [
        query["sql"]
        for query in queries.captured_queries
        if 'FROM "vault_country"' in query["sql"] or 'FROM "vault_currency"' in query["sql"]
    ]
    assert read
    assert sum("WHERE" not in sql for sql in read) == whole_lists


def test_a_place_named_like_a_hidden_story_says_nothing() -> None:
    make_fiction("Hoa Sữa CANARY-PRIVATE", nsfw=True)
    [row] = preview({"Tên": "Hoa Sữa CANARY-PRIVATE"}).rows
    assert (row.status, row.matches, row.note) == (RowStatus.NEW, [], "")
    owner = make_owner_client()
    for path in (URL, f"{URL}template.csv", "/api/export/places"):
        assert "CANARY-PRIVATE" not in owner.get(path).content.decode()


def test_a_place_cannot_be_marked_nsfw_by_its_file() -> None:
    upload = as_upload("---\nNSFW: true\n---\n# Quán CANARY-PRIVATE".encode(), FileKind.MARKDOWN)
    [row] = preview_import("places", mode=PUBLIC, upload=upload).rows
    assert (row.status, row.name) == (RowStatus.ERROR, "")
    for table, kind in (
        ("Tên,NSFW\nQuán CANARY-PRIVATE,✓".encode(), FileKind.CSV),
        (json_file({"Tên": "Quán CANARY-PRIVATE", "NSFW": True}), FileKind.JSON),
    ):
        with pytest.raises(FileError, match="Cột “NSFW” không có trong mẫu Địa điểm"):
            preview_import("places", mode=PUBLIC, upload=as_upload(table, kind))


def test_unknown_lines_of_a_markdown_file_end_the_review() -> None:
    data = "---\nmón: phở bò\n---\n# Phở Gió\n\nNước trong.".encode()
    write(as_upload(data, FileKind.MARKDOWN))
    review = selectors.list_places(mode=PUBLIC).get().review
    assert review == "Nước trong.\n\nThông tin khác từ file:\nmón: phở bò"
