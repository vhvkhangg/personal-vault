from datetime import UTC, datetime

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.location.models import Place, Province, Ward
from apps.location.tests.factories import PRIVATE, T0, country_id, currency_id, make_place
from apps.vault import services as vault
from apps.vault.models import NameLanguage, SyncChange, Tag
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

JSON = "application/json"
URL = "/api/places"
SECTION_URL = "/api/nsfw/places"
TITLE = "Phở Gió"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


@pytest.mark.parametrize("private", [False, True])
def test_place_http_list_create_detail_and_patch(owner: Client, private: bool) -> None:
    if private:
        unlock(owner)
    ward = Ward.objects.get(name="Phường Bến Thành")
    added = owner.post(
        URL,
        {
            "names": [{"text": TITLE, "language": "vi"}],
            "ward": str(ward.pk),
            "place_type": "food",
            "status": "visited",
            "street": "12  Hoa Sữa",
            "coordinates": "10.7723,106.698",
            "review": "Tái nạm",
        },
        content_type=JSON,
    )
    assert added.status_code == 201
    payload = added.json()
    key = payload["id"]
    assert payload["name"] == TITLE
    assert payload["kind"] == "location.place"
    assert payload["latitude"] == "10.772300"
    assert payload["longitude"] == "106.698000"
    assert payload["ward"] == {"id": str(ward.pk), "name": ward.name, "closed": False}
    assert payload["province"] == {
        "id": str(ward.province_id),
        "name": ward.province.name,
        "closed": False,
    }
    assert payload["country"] == country_id("VN")
    assert payload["address"] == "12 Hoa Sữa, Phường Bến Thành, Thành phố Hồ Chí Minh"
    detail = f"{URL}/{key}"
    assert owner.get(detail).json() == payload
    updated = owner.patch(detail, {"coordinates": ""}, content_type=JSON)
    assert updated.status_code == 200
    assert updated.json()["latitude"] is updated.json()["longitude"] is None
    invalid = owner.patch(detail, {"name": "Tên khác"}, content_type=JSON)
    assert invalid.status_code == 422
    assert owner.patch(detail, {"ward": str(new_id())}, content_type=JSON).status_code == 404
    other = make_place("Chỗ khác")
    tag = Tag.objects.get(name="Cổ Trang")
    vault.tag_entry(other.pk, tag.pk, mode=PRIVATE, now=T0)
    assert owner.put(f"/api/entries/{key}/tags/{tag.pk}").status_code == 204
    assert (
        owner.put(f"/api/entries/{key}/favorite", {"favorite": True}, content_type=JSON).status_code
        == 200
    )
    query: dict[str, str | int] = {
        "type": "food",
        "status": "visited",
        "province": str(ward.province_id),
        "country": country_id("VN"),
        "tags": str(tag.pk),
        "favorite": "true",
        "limit": 1,
    }
    filtered = owner.get(URL, query).json()
    assert filtered["count"] == 1
    assert [row["id"] for row in filtered["items"]] == [key]
    assert owner.get(URL, {"limit": 1, "offset": 1}).json()["count"] == 2


def test_hidden_places_and_missing_ids_have_identical_public_responses(owner: Client) -> None:
    hidden = make_place("Quán CANARY-PRIVATE", nsfw=True, review="CANARY-PRIVATE")
    trashed = make_place("Quán đã xóa")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    missing = str(new_id())
    for key in (hidden.pk, trashed.pk, missing):
        path = f"{URL}/{key}"
        for response in (owner.get(path), owner.patch(path, {"review": "Mới"}, content_type=JSON)):
            assert (response.status_code, response.json()) == (404, {"detail": "Không tìm thấy."})
    assert owner.get(URL).json() == {"count": 0, "items": []}
    unlock(owner)
    detail = f"{SECTION_URL}/{hidden.pk}"
    assert owner.get(detail).status_code == 200
    assert (
        owner.patch(detail, {"review": "Mới CANARY-PRIVATE"}, content_type=JSON).status_code == 200
    )
    assert owner.get(SECTION_URL).json()["count"] == 1
    assert owner.get(URL).json()["count"] == 0


def test_http_address_validation_returns_the_public_ward_message(owner: Client) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    other = Province.objects.get(name="Tỉnh Lâm Đồng")
    place = make_place(ward=ward.pk)
    bad = owner.patch(f"{URL}/{place.pk}", {"province": str(other.pk)}, content_type=JSON)
    assert bad.status_code == 400
    assert bad.json() == {
        "detail": "Phường/xã này thuộc Thành phố Hồ Chí Minh, không thuộc tỉnh/thành đã chọn. "
        "Để trống ô Tỉnh/thành thì app tự điền."
    }


def test_patching_only_the_ward_moves_the_place_to_its_province(owner: Client) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    destination = Ward.objects.select_related("province").get(name="Phường Xuân Hương - Đà Lạt")
    place = make_place(ward=ward.pk)
    detail = f"{URL}/{place.pk}"

    edited = owner.patch(detail, {"ward": str(destination.pk)}, content_type=JSON)

    assert edited.status_code == 200
    assert edited.json()["ward"]["id"] == str(destination.pk)
    assert edited.json()["province"]["id"] == str(destination.province_id)
    assert edited.json()["address"] == f"{destination.name}, {destination.province.name}"
    assert owner.get(detail).json() == edited.json()


def test_reference_routes_have_the_same_open_rows_in_both_modes(owner: Client) -> None:
    first = Province.objects.get(name="Tỉnh An Giang")
    ward = Ward.objects.get(name="Phường Bến Thành")
    Ward.objects.filter(pk=ward.pk).update(closed=True)
    Province.objects.filter(name="Tỉnh Cao Bằng").update(closed=True)
    provinces = "/api/provinces"
    wards = f"{provinces}/{ward.province_id}/wards"
    listing = owner.get(provinces).json()
    assert listing[0] == {"id": str(first.pk), "code": first.code, "name": first.name}
    assert len(listing) == 33
    ward_list = owner.get(wards).json()
    assert ward_list
    assert str(ward.pk) not in {row["id"] for row in ward_list}
    assert list(ward_list[0]) == ["id", "code", "name"]
    for mode in range(2):
        assert owner.get(provinces).json() == listing
        assert owner.get(wards).json() == ward_list
        closed = Province.objects.get(name="Tỉnh Cao Bằng")
        for key in (closed.pk, new_id()):
            assert owner.get(f"{provinces}/{key}/wards").status_code == 404
        if mode == 0:
            unlock(owner)


def test_search_dedup_and_export_use_place_visibility(owner: Client) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    place = make_place(
        ward=ward.pk,
        street="12 Hoa Sữa",
        review="Tái nạm\nNước trong",
        coordinates="10.7723,106.698",
        place_type="food",
        status="visited",
        last_visited_on="12/2026",
        price="50k-80k",
    )
    make_place("Ánh Sáng")
    hidden = make_place(
        "Nhà CANARY-PRIVATE",
        ward=ward.pk,
        street="Hoa Sữa CANARY-PRIVATE",
        review="Bí mật CANARY-PRIVATE",
        nsfw=True,
    )
    vault.add_name(
        place.pk, mode=PRIVATE, text="Draft", language=NameLanguage.EN, primary=False, now=T0
    )
    vault.set_rating(place.pk, mode=PRIVATE, rating=8, now=T0)
    vault.set_favorite(place.pk, mode=PRIVATE, favorite=True, now=T0)
    vault.tag_entry(place.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)

    def found(term: str, api: str = "/api") -> set[str]:
        answer = owner.post(
            f"{api}/search/module", {"module": "location", "text": term}, content_type=JSON
        )
        assert answer.status_code == 200
        return {row["id"] for row in answer.json()["items"]}

    for term in ("bến thành", "hoa sữa", "tái nạm"):
        assert found(term) == {str(place.pk)}
    dedup = owner.post(
        "/api/dedup", {"kind": "location.place", "text": "phở gió"}, content_type=JSON
    ).json()
    assert [row["entry_id"] for row in dedup["exact"]] == [str(place.pk)]
    assert make_place("phở gió").pk != place.pk
    report = owner.get("/api/export/places")
    assert report["Content-Disposition"] == 'attachment; filename="places.md"'
    md = report.content.decode()
    assert "# Địa điểm" in md
    assert (
        "| Tên | Tên khác | Loại | Trạng thái | Ghé gần nhất | Số nhà, đường | Phường/xã |"
        " Tỉnh/thành | Quốc gia | Tọa độ | Giá | Tiền tệ |"
        " Điểm | Yêu thích | Tag | Cập nhật | Nhận xét |"
    ) in md
    assert (
        "| Phở Gió | Draft | Quán ăn | Đã đến | 12/2026 | 12 Hoa Sữa | Phường Bến Thành |"
        " Thành phố Hồ Chí Minh | Việt Nam | 10.772300, 106.698000 | 50.000 - 80.000 | VND |"
        " 8 | ★ | HE | 14/12/2026 | Tái nạm Nước trong |"
    ) in md
    assert f"| Ánh Sáng |{'  |' * 14} 14/12/2026 |  |" in md
    assert md.index("| Ánh Sáng |") < md.index("| Phở Gió |")
    assert "CANARY-PRIVATE" not in md
    unlock(owner)
    assert found("bến thành") == {str(place.pk)}
    assert found("bến thành", "/api/nsfw") == {str(hidden.pk)}
    assert "CANARY-PRIVATE" not in owner.get("/api/export/places").content.decode()


def test_the_export_marks_merged_units_and_asks_no_query_per_place(owner: Client) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    make_place(ward=ward.pk, price="4.50", currency=currency_id("USD"))
    Ward.objects.filter(pk=ward.pk).update(closed=True)
    Province.objects.filter(pk=ward.province_id).update(closed=True)

    def exported() -> tuple[str, int]:
        with CaptureQueriesContext(connection) as queries:
            text = owner.get("/api/export/places").content.decode()
        return text, len(queries)

    text, one = exported()
    assert (
        "| Phường Bến Thành (đã sáp nhập) | Thành phố Hồ Chí Minh (đã sáp nhập) | Việt Nam |"
        "  | 4.50 | USD |"
    ) in text
    for number in range(3):
        make_place(f"Quán {number}", country=country_id("JP"), price="1.000")
    assert exported()[1] == one


def test_create_place_refuses_unknown_keys_and_the_nsfw_mark(owner: Client) -> None:
    base = {"names": [{"text": "Quán thử", "language": "vi"}]}
    for unlocked in (False, True):
        if unlocked:
            unlock(owner)
        for key in ("nsfw", "reviews"):
            refused = owner.post(URL, {**base, key: True}, content_type=JSON)
            assert refused.status_code == 422
    assert not Place.objects.exists()


def test_place_http_last_visited_on_create_patch_clear_and_refuse(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FixedClock:
        def now(self) -> datetime:
            return datetime(2026, 12, 20, 9, 20, tzinfo=UTC)

    monkeypatch.setattr(vault, "clock", FixedClock())
    message = (
        "Ngày ghi như 12/05/2019, 05/2019 hoặc 2019, từ năm 1900 đến hôm nay; "
        "để trống nếu không nhớ."
    )

    bad_create = owner.post(
        URL,
        {"names": [{"text": TITLE, "language": "vi"}], "last_visited_on": "31/02/2026"},
        content_type=JSON,
    )
    assert (bad_create.status_code, bad_create.json()) == (400, {"detail": message})
    assert not Place.objects.exists()

    created = owner.post(
        URL,
        {
            "names": [{"text": TITLE, "language": "vi"}],
            "status": "want",
            "last_visited_on": "12/2026",
        },
        content_type=JSON,
    )
    assert created.status_code == 201
    payload = created.json()
    assert (payload["last_visited_on"], payload["status"]) == ("2026-12", "visited")
    detail = f"{URL}/{payload['id']}"
    assert owner.get(detail).json()["last_visited_on"] == "2026-12"

    place = Place.objects.get(pk=payload["id"])
    rev_before = place.rev
    bad_patch = owner.patch(detail, {"last_visited_on": "hôm qua"}, content_type=JSON)
    assert (bad_patch.status_code, bad_patch.json()) == (400, {"detail": message})
    place.refresh_from_db()
    assert (place.last_visited_on, place.rev) == ("2026-12", rev_before)

    patched = owner.patch(detail, {"last_visited_on": "20/12/2026"}, content_type=JSON)
    assert patched.status_code == 200
    assert patched.json()["last_visited_on"] == "2026-12-20"
    assert owner.get(detail).json()["last_visited_on"] == "2026-12-20"

    cleared = owner.patch(detail, {"last_visited_on": ""}, content_type=JSON)
    assert cleared.status_code == 200
    assert (cleared.json()["last_visited_on"], cleared.json()["status"]) == ("", "visited")


def test_place_http_price_create_patch_currency_and_refusals(owner: Client) -> None:
    vnd = currency_id("VND")
    usd = currency_id("USD")
    kwd = currency_id("KWD")
    message = "Giá ghi như 45.000 hoặc 50.000 - 80.000, số nhỏ đứng trước."

    # Create without price: price is "" and currency is null.
    bare = owner.post(URL, {"names": [{"text": "Chỗ trống", "language": "vi"}]}, content_type=JSON)
    assert bare.status_code == 201
    assert (bare.json()["price"], bare.json()["currency"]) == ("", None)
    # Null or USD currency alone on an unpriced place stays empty.
    for cur in (None, usd):
        res = owner.patch(f"{URL}/{bare.json()['id']}", {"currency": cur}, content_type=JSON)
        assert res.status_code == 200
        assert (res.json()["price"], res.json()["currency"]) == ("", None)

    # Create with price alone defaults to VND and answers grouped box text.
    created = owner.post(
        URL,
        {"names": [{"text": TITLE, "language": "vi"}], "price": "50.000 - 80.000"},
        content_type=JSON,
    )
    assert created.status_code == 201
    payload = created.json()
    assert (payload["price"], payload["currency"]) == ("50.000 - 80.000", vnd)
    detail = f"{URL}/{payload['id']}"
    assert owner.get(detail).json() == payload

    # Patch price alone keeps VND.
    single = owner.patch(detail, {"price": "50k"}, content_type=JSON)
    assert single.status_code == 200
    assert (single.json()["price"], single.json()["currency"]) == ("50.000", vnd)

    # Patch currency alone: VND 50.000 -> USD keeps number (50,000.00 USD).
    to_usd = owner.patch(detail, {"currency": usd}, content_type=JSON)
    assert to_usd.status_code == 200
    assert (to_usd.json()["price"], to_usd.json()["currency"]) == ("50,000.00", usd)

    # Patch price alone on a USD place keeps USD.
    four_fifty = owner.patch(detail, {"price": "4.50"}, content_type=JSON)
    assert four_fifty.status_code == 200
    assert (four_fifty.json()["price"], four_fifty.json()["currency"]) == ("4.50", usd)

    # Patch currency alone: USD 4.50 -> VND (explicit or null) is refused with nothing written.
    place = Place.objects.get(pk=payload["id"])
    rev_before = place.rev
    outbox_before = SyncChange.objects.filter(entity_id=place.pk).count()
    for target in (vnd, None):
        refused_vnd = owner.patch(detail, {"currency": target}, content_type=JSON)
        assert (refused_vnd.status_code, refused_vnd.json()) == (400, {"detail": message})

    # Unknown currency returns 404; null price and wrong types return 400/422; nothing written.
    unknown = owner.patch(detail, {"currency": str(new_id())}, content_type=JSON)
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "Không tìm thấy."})
    for bad_body in (
        {"price": None},
        {"price": 50_000},
        {"currency": 123},
        {"currency": "not-a-uuid"},
        {"price": "80-50"},
    ):
        bad = owner.patch(detail, bad_body, content_type=JSON)
        assert bad.status_code in (400, 422)
    place.refresh_from_db()
    assert (place.price_low, place.price_high, str(place.currency_id), place.rev) == (
        450,
        None,
        usd,
        rev_before,
    )
    assert SyncChange.objects.filter(entity_id=place.pk).count() == outbox_before

    # USD 4.00 -> VND (explicit and via currency: null) becomes 4 VND.
    assert owner.patch(detail, {"price": "4.00"}, content_type=JSON).status_code == 200
    to_vnd = owner.patch(detail, {"currency": None}, content_type=JSON)
    assert to_vnd.status_code == 200
    assert (to_vnd.json()["price"], to_vnd.json()["currency"]) == ("4", vnd)

    # Sent currency: null with a typed price on a USD place switches to VND.
    assert (
        owner.patch(detail, {"price": "12.50", "currency": usd}, content_type=JSON).status_code
        == 200
    )
    null_with_price = owner.patch(detail, {"price": "50000", "currency": None}, content_type=JSON)
    assert null_with_price.status_code == 200
    assert (null_with_price.json()["price"], null_with_price.json()["currency"]) == ("50.000", vnd)

    # KWD -> VND (single and range) rescales whole units, not x1000.
    kwd_single = owner.post(
        URL,
        {"names": [{"text": "KWD đơn", "language": "vi"}], "price": "5.000", "currency": kwd},
        content_type=JSON,
    )
    assert kwd_single.status_code == 201
    assert kwd_single.json()["price"] == "5.000"
    kwd_single_vnd = owner.patch(
        f"{URL}/{kwd_single.json()['id']}", {"currency": vnd}, content_type=JSON
    )
    assert kwd_single_vnd.status_code == 200
    assert (kwd_single_vnd.json()["price"], kwd_single_vnd.json()["currency"]) == ("5", vnd)

    kwd_range = owner.post(
        URL,
        {
            "names": [{"text": "KWD khoảng", "language": "vi"}],
            "price": "5.000 - 12.000",
            "currency": kwd,
        },
        content_type=JSON,
    )
    assert kwd_range.status_code == 201
    assert kwd_range.json()["price"] == "5.000 - 12.000"
    kwd_range_vnd = owner.patch(
        f"{URL}/{kwd_range.json()['id']}", {"currency": vnd}, content_type=JSON
    )
    assert kwd_range_vnd.status_code == 200
    assert (kwd_range_vnd.json()["price"], kwd_range_vnd.json()["currency"]) == ("5 - 12", vnd)

    # Sending both price and currency is idempotent: reads the text in the new currency both times,
    # and the second identical PATCH writes nothing.
    kwd_both = owner.post(
        URL,
        {"names": [{"text": "KWD hai khóa", "language": "vi"}], "price": "5.000", "currency": kwd},
        content_type=JSON,
    )
    assert kwd_both.status_code == 201
    both_id = kwd_both.json()["id"]
    first_both = owner.patch(
        f"{URL}/{both_id}", {"price": "5.000", "currency": vnd}, content_type=JSON
    )
    assert first_both.status_code == 200
    assert (first_both.json()["price"], first_both.json()["currency"]) == ("5.000", vnd)
    both_row = Place.objects.get(pk=both_id)
    both_rev = both_row.rev
    both_outbox = SyncChange.objects.filter(entity_id=both_row.pk).count()
    second_both = owner.patch(
        f"{URL}/{both_id}", {"price": "5.000", "currency": vnd}, content_type=JSON
    )
    assert second_both.status_code == 200
    assert (second_both.json()["price"], second_both.json()["currency"]) == ("5.000", vnd)
    both_row.refresh_from_db()
    assert (both_row.price_low, both_row.rev) == (5_000, both_rev)
    assert SyncChange.objects.filter(entity_id=both_row.pk).count() == both_outbox

    # Limit case: 10^13 VND -> USD refused with nothing written.
    huge = owner.post(
        URL,
        {"names": [{"text": "Quán lớn", "language": "vi"}], "price": str(10**13)},
        content_type=JSON,
    )
    assert huge.status_code == 201
    huge_id = huge.json()["id"]
    huge_row = Place.objects.get(pk=huge_id)
    huge_rev = huge_row.rev
    huge_refused = owner.patch(f"{URL}/{huge_id}", {"currency": usd}, content_type=JSON)
    assert (huge_refused.status_code, huge_refused.json()) == (400, {"detail": message})
    huge_row.refresh_from_db()
    assert (huge_row.price_low, str(huge_row.currency_id), huge_row.rev) == (10**13, vnd, huge_rev)

    # Clearing price empties currency too.
    cleared = owner.patch(detail, {"price": ""}, content_type=JSON)
    assert cleared.status_code == 200
    assert (cleared.json()["price"], cleared.json()["currency"]) == ("", None)
