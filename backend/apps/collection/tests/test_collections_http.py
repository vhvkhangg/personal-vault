from uuid import UUID

import pytest
from django.test import Client

from apps.collection import selectors, services
from apps.collection.models import Collection
from apps.collection.tests.factories import PRIVATE, PUBLIC, T0, make_collection
from apps.knowledge.tests.factories import make_note
from apps.vault import services as vault
from apps.vault.models import NameLanguage, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import Sensitivity
from tests.helpers import make_owner_client, unlock

COLLECTIONS = "/api/collections"
ITEMS = "/api/collection-items"
JSON = "application/json"
NOT_FOUND = (404, {"detail": "Không tìm thấy."})
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def test_create_list_detail_patch_and_filters(owner: Client) -> None:
    response = owner.post(
        COLLECTIONS,
        {
            "names": [{"text": "Bộ sưu tập thử", "language": "vi"}],
            "description": "  Giới thiệu ",
        },
        content_type=JSON,
    )
    assert response.status_code == 201
    created = response.json()
    assert created["item_count"] == 0
    assert created["sensitivity"] == "PUBLIC"
    assert created["description"] == "Giới thiệu"
    entry_id = created["id"]
    url = f"{COLLECTIONS}/{entry_id}"
    assert owner.get(url).json() == created
    response = owner.patch(url, {"description": "Mới"}, content_type=JSON)
    assert response.status_code == 200
    assert response.json()["description"] == "Mới"
    refused = owner.patch(url, {"name": "x"}, content_type=JSON)
    assert (refused.status_code, refused.json()) == (
        400,
        {"detail": "Bộ sưu tập chỉ đổi được mô tả."},
    )
    make_collection("Bộ khác")
    tag = Tag.objects.get(name="HE").pk
    vault.tag_entry(UUID(entry_id), tag, mode=PRIVATE, now=T0)
    vault.set_favorite(UUID(entry_id), mode=PRIVATE, favorite=True, now=T0)
    page = owner.get(COLLECTIONS, {"tags": str(tag), "favorite": "true", "limit": "1"}).json()
    assert page["count"] == 1
    assert [item["id"] for item in page["items"]] == [entry_id]
    page = owner.get(COLLECTIONS, {"limit": 1, "offset": 1}).json()
    assert (page["count"], len(page["items"])) == (2, 1)


def test_items_return_visible_ranks_and_private_and_missing_ids_answer_alike(owner: Client) -> None:
    row = make_collection()
    hidden_row = make_collection("Bộ CANARY-PRIVATE", nsfw=True)
    hidden = make_note("Mục CANARY-PRIVATE", nsfw=True)
    first = services.add_item(row.pk, mode=PRIVATE, entry_id=hidden.pk, note="CANARY-PRIVATE")
    public = make_note("Mục thử")
    url = f"{COLLECTIONS}/{row.pk}/items"
    response = owner.post(url, {"entry": str(public.pk), "position": 10}, content_type=JSON)
    assert response.status_code == 201
    data = response.json()
    assert data == {
        "id": data["id"],
        "rank": 1,
        "note": "",
        "entry": {
            "id": str(public.pk),
            "name": "Mục thử",
            "kind": "knowledge.note",
            "kind_label": "Ghi chú",
        },
    }
    assert owner.get(url).json() == [data]
    assert owner.get(f"{COLLECTIONS}/{row.pk}").json()["item_count"] == 1
    for entry_id in (hidden_row.pk, new_id()):
        detail = f"{COLLECTIONS}/{entry_id}"
        for refused in (
            owner.get(detail),
            owner.patch(detail, {}, content_type=JSON),
            owner.get(f"{detail}/items"),
            owner.post(f"{detail}/items", {"entry": str(public.pk)}, content_type=JSON),
        ):
            assert (refused.status_code, refused.json()) == NOT_FOUND
    for item_id in (first.pk, new_id()):
        detail = f"{ITEMS}/{item_id}"
        for refused in (owner.patch(detail, {"note": ""}, content_type=JSON), owner.delete(detail)):
            assert (refused.status_code, refused.json()) == NOT_FOUND
    for entry_id in (hidden.pk, new_id()):
        refused = owner.post(url, {"entry": str(entry_id)}, content_type=JSON)
        assert (refused.status_code, refused.json()) == NOT_FOUND
    item_url = f"{ITEMS}/{data['id']}"
    response = owner.patch(item_url, {"note": "  Chú thích ", "position": 1}, content_type=JSON)
    assert response.status_code == 200
    assert response.json() == {**data, "note": "Chú thích"}
    assert owner.patch(item_url, {"entry": str(hidden.pk)}, content_type=JSON).status_code == 400
    assert owner.delete(item_url).status_code == 204
    assert owner.get(url).json() == []


@pytest.mark.parametrize("value", [True, "1", 32_768, 0])
def test_http_rank_is_a_bounded_integer(owner: Client, value: object) -> None:
    row, item = make_collection(), make_note()
    response = owner.post(
        f"{COLLECTIONS}/{row.pk}/items",
        {
            "entry": str(item.pk),
            "position": value,
        },
        content_type=JSON,
    )
    assert response.status_code == 400
    assert response.json() == {"detail": "Thứ tự từ 1 đến 32 767."}
    assert selectors.list_items(row.pk, mode=PUBLIC) == []


def test_module_search_only_indexes_collection_text_and_dedup_uses_kind(owner: Client) -> None:
    row = make_collection("Bản tuyển chọn", description="Thời tiết mùa đông")
    note = make_note("Cây sồi bạc")
    services.add_item(row.pk, mode=PUBLIC, entry_id=note.pk, note="Hoa màu tím")
    for term, expected in [("mùa đông", [str(row.pk)]), ("cây sồi", []), ("màu tím", [])]:
        result = owner.post(
            "/api/search/module", {"module": "collection", "text": term}, content_type=JSON
        )
        assert result.status_code == 200
        assert [item["id"] for item in result.json()["items"]] == expected
    dedup = owner.post(
        "/api/dedup", {"text": "Bản tuyển chọn", "kind": "collection.collection"}, content_type=JSON
    )
    assert [item["entry_id"] for item in dedup.json()["exact"]] == [str(row.pk)]


def test_export_formats_visible_items_and_marks_their_derived_privacy(owner: Client) -> None:
    row = make_collection("Bản thử", description="Dòng một\nDòng hai")
    hidden_row = make_collection("Bộ CANARY-PRIVATE", nsfw=True)
    public_row = make_collection("Bộ công khai")
    shown, hidden = make_note("Mục A"), make_note("Mục CANARY-PRIVATE", nsfw=True)
    vault.add_name(
        row.pk, mode=PRIVATE, text="Draft", language=NameLanguage.EN, primary=False, now=T0
    )
    vault.tag_entry(row.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)
    vault.set_favorite(row.pk, mode=PRIVATE, favorite=True, now=T0)
    services.add_item(row.pk, mode=PRIVATE, entry_id=hidden.pk, note="CANARY-PRIVATE")
    services.add_item(row.pk, mode=PRIVATE, entry_id=shown.pk, note="Nhớ đọc\nlại")
    services.add_item(hidden_row.pk, mode=PRIVATE, entry_id=shown.pk)
    services.add_item(public_row.pk, mode=PUBLIC, entry_id=shown.pk)
    response = owner.get("/api/export/collections")
    assert response.status_code == 200
    assert response["Content-Disposition"] == 'attachment; filename="collections.md"'
    public = response.content.decode()
    assert public.startswith("# Bộ sưu tập\n")
    assert "| Tên | Tên khác | Tag | Yêu thích | Cập nhật | Số mục | Các mục | Mô tả |" in public
    assert (
        "| Bản thử | Draft | HE | ★ | 13/12/2026 | 1 | "
        "1. Mục A (Ghi chú) — Nhớ đọc lại | Dòng một Dòng hai |" in public
    )
    assert "CANARY-PRIVATE" not in public
    unlock(owner)
    private = owner.get("/api/export/collections", {"include_private": "true"}).content.decode()
    assert (
        "1. Mục CANARY-PRIVATE (Ghi chú) — CANARY-PRIVATE; "
        "2. Mục A (Ghi chú) — Nhớ đọc lại | Dòng một Dòng hai | ✓ |" in private
    )
    assert "| Bộ CANARY-PRIVATE |  |  |  | 13/12/2026 | 1 | 1. Mục A (Ghi chú) |  | ✓ |" in private
    assert "| Bộ công khai |  |  |  | 13/12/2026 | 1 | 1. Mục A (Ghi chú) |  |  |" in private


def test_create_collection_refuses_unknown_keys_and_creates_private_in_one_step(
    owner: Client,
) -> None:
    base = {"names": [{"text": "Bộ CANARY-PRIVATE", "language": "vi"}]}
    pin = owner.post(COLLECTIONS, {**base, "sensitivity_override": "PUBLIC"}, content_type=JSON)
    assert (pin.status_code, pin.json()) == (
        400,
        {"detail": vault.PublicModeCanOnlyHide.public_message},
    )
    typo = owner.post(COLLECTIONS, {**base, "sensitivity_overide": "PRIVATE"}, content_type=JSON)
    assert typo.status_code == 422
    assert not Collection.objects.exists()

    unlock(owner)
    created = owner.post(
        COLLECTIONS, {**base, "sensitivity_override": "PRIVATE"}, content_type=JSON
    )
    assert created.status_code == 201
    collection_id = created.json()["id"]
    assert created.json()["sensitivity"] == "PRIVATE"
    collection = Collection.objects.get(pk=collection_id)
    assert collection.sensitivity_override == Sensitivity.PRIVATE
    assert SyncChange.objects.filter(entity_id=collection.pk).count() == 2
    assert owner.post("/api/privacy/lock").status_code == 204
    assert owner.get(f"{COLLECTIONS}/{collection_id}").status_code == 404
