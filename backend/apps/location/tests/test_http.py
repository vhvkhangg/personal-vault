import pytest
from django.test import Client

from apps.location.models import Place, Province, Ward
from apps.location.tests.factories import PRIVATE, T0, country_id, make_place
from apps.vault import services as vault
from apps.vault.models import NameLanguage, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import Sensitivity
from tests.helpers import make_owner_client, unlock

JSON = "application/json"
URL = "/api/places"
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
    flags: list[dict[str, object]] = [
        {"nsfw": True},
        {"sensitivity_override": "PRIVATE"},
        {"sensitivity_override": "PUBLIC"},
    ]
    for fields in flags:
        data: dict[str, object] = {
            "names": [{"text": "Quán CANARY-PRIVATE", "language": "vi"}],
            **fields,
        }
        assert owner.post(URL, data, content_type=JSON).status_code == 400
    unlock(owner)
    detail = f"{URL}/{hidden.pk}"
    assert owner.get(detail).status_code == 200
    assert (
        owner.patch(detail, {"review": "Mới CANARY-PRIVATE"}, content_type=JSON).status_code == 200
    )
    assert owner.get(URL).json()["count"] == 1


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
    )
    make_place("Ánh Sáng")
    hidden = make_place(
        "Nhà CANARY-PRIVATE",
        ward=ward.pk,
        street="Hoa Sữa CANARY-PRIVATE",
        review="Bí mật CANARY-PRIVATE",
        sensitivity_override=Sensitivity.PRIVATE,
    )
    vault.add_name(
        place.pk, mode=PRIVATE, text="Draft", language=NameLanguage.EN, primary=False, now=T0
    )
    vault.set_rating(place.pk, mode=PRIVATE, rating=8, now=T0)
    vault.set_favorite(place.pk, mode=PRIVATE, favorite=True, now=T0)
    vault.tag_entry(place.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)

    def found(term: str) -> set[str]:
        answer = owner.post(
            "/api/search/module", {"module": "location", "text": term}, content_type=JSON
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
        "| Tên | Tên khác | Loại | Trạng thái | Địa chỉ | Quốc gia | Tọa độ |"
        " Điểm | Yêu thích | Tag | Cập nhật | Nhận xét |"
    ) in md
    assert (
        "| Phở Gió | Draft | Quán ăn | Đã đến | 12 Hoa Sữa, Phường Bến Thành,"
        " Thành phố Hồ Chí Minh | Việt Nam | 10.772300, 106.698000 | 8 | ★ | HE |"
        " 14/12/2026 | Tái nạm Nước trong |"
    ) in md
    assert md.index("| Ánh Sáng |") < md.index("| Phở Gió |")
    assert "CANARY-PRIVATE" not in md
    unlock(owner)
    assert found("bến thành") == {str(place.pk), str(hidden.pk)}
    assert "CANARY-PRIVATE" in owner.get("/api/export/places?include_private=true").content.decode()


def test_create_place_refuses_unknown_keys_and_creates_private_in_one_step(owner: Client) -> None:
    base = {"names": [{"text": "Quán CANARY-PRIVATE", "language": "vi"}]}
    pin = owner.post(URL, {**base, "sensitivity_override": "PUBLIC"}, content_type=JSON)
    assert (pin.status_code, pin.json()) == (
        400,
        {"detail": vault.PublicModeCanOnlyHide.public_message},
    )
    typo = owner.post(URL, {**base, "sensitivity_overide": "PRIVATE"}, content_type=JSON)
    assert typo.status_code == 422
    assert not Place.objects.exists()

    unlock(owner)
    created = owner.post(URL, {**base, "sensitivity_override": "PRIVATE"}, content_type=JSON)
    assert created.status_code == 201
    place_id = created.json()["id"]
    assert created.json()["sensitivity"] == "PRIVATE"
    place = Place.objects.get(pk=place_id)
    assert place.sensitivity_override == Sensitivity.PRIVATE
    assert SyncChange.objects.filter(entity_id=place.pk).count() == 2
    assert owner.post("/api/privacy/lock").status_code == 204
    assert owner.get(f"{URL}/{place_id}").status_code == 404
