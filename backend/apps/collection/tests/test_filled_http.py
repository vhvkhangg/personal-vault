"""A collection that fills itself through the API, and on the admin's edit page as it is until
that page shows the conditions (docs/modules/small-gaps.md → 3. Collections, API)."""

from typing import Any

import pytest
from django.test import Client

from apps.collection.models import Collection
from apps.collection.tests.factories import make_collection, make_filled
from apps.fiction.tests.factories import make_fiction
from apps.vault.models import SyncChange
from tests.helpers import form_token, make_owner_client, unlock

COLLECTIONS = "/api/collections"
JSON = "application/json"
FICTION = "fiction.fiction"
FIXED = {"detail": "Cách xếp mục chọn lúc tạo nên không đổi được."}
FILLS_ITSELF = {"detail": "Bộ này tự đầy theo điều kiện. Sửa điều kiện thay vì thêm mục."}
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def _new(rule: Any, name: str = "Bộ thử") -> dict[str, Any]:
    return {"names": [{"text": name, "language": "vi"}], "rule": rule}


def test_a_self_filling_collection_is_made_and_answers_its_items(owner: Client) -> None:
    story = make_fiction("Truyện A")
    made = owner.post(COLLECTIONS, _new({"kinds": [FICTION]}), content_type=JSON)
    assert (made.status_code, made.json()["item_count"]) == (201, 1)
    url = f"{COLLECTIONS}/{made.json()['id']}"
    assert owner.get(url).json() == made.json()
    assert owner.get(COLLECTIONS).json()["items"] == [made.json()]
    assert owner.get(f"{url}/items").json() == [
        {
            "id": None, "rank": 1, "note": "",
            "entry": {
                "id": str(story.pk), "name": "Truyện A", "kind": FICTION, "kind_label": "Truyện",
            },
        }
    ]  # fmt: skip
    held = owner.get(f"/api/entries/{story.pk}/collections").json()
    assert held == [{"id": made.json()["id"], "name": "Bộ thử", "filled": True}]


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        ({}, "Chọn ít nhất một điều kiện."),
        ({"country": "VN"}, "Điều kiện không hợp lệ. Hãy tải lại trang rồi chọn lại."),
        ("x", "Điều kiện không hợp lệ. Hãy tải lại trang rồi chọn lại."),
        ({"rating_from": True}, "Điểm là số nguyên từ 1 đến 10, hoặc để trống."),
    ],
)
def test_a_rule_refused_says_why(owner: Client, rule: Any, message: str) -> None:
    made = owner.post(COLLECTIONS, _new(rule), content_type=JSON)
    assert (made.status_code, made.json()) == (400, {"detail": message})
    assert not Collection.objects.exists()


def test_a_null_rule_makes_one_by_hand(owner: Client) -> None:
    assert owner.post(COLLECTIONS, _new(None), content_type=JSON).status_code == 201
    assert Collection.objects.get().rule is None


def test_the_rule_is_patched(owner: Client) -> None:
    make_fiction()
    row = make_filled({"favorite": True})
    url = f"{COLLECTIONS}/{row.pk}"
    changed = owner.patch(url, {"rule": {"kinds": [FICTION]}}, content_type=JSON)
    assert (changed.status_code, changed.json()["item_count"]) == (200, 1)
    row.refresh_from_db()
    assert row.rule is not None
    assert (row.rule["kinds"], row.rule["favorite"]) == ([FICTION], False)


def test_the_way_of_filling_is_refused_both_ways(owner: Client) -> None:
    for row, rule in (
        (make_collection(), {"favorite": True}),
        (make_filled({"favorite": True}), None),
    ):
        answer = owner.patch(f"{COLLECTIONS}/{row.pk}", {"rule": rule}, content_type=JSON)
        assert (answer.status_code, answer.json()) == (400, FIXED)


def test_an_item_is_refused(owner: Client) -> None:
    row, story = make_filled({"favorite": True}), make_fiction()
    answer = owner.post(
        f"{COLLECTIONS}/{row.pk}/items", {"entry": str(story.pk)}, content_type=JSON
    )
    assert (answer.status_code, answer.json()) == (400, FILLS_ITSELF)


def test_the_nsfw_section_makes_one_of_nsfw_entries(owner: Client) -> None:
    make_fiction("Truyện")
    make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    unlock(owner)
    made = owner.post(
        "/api/nsfw/collections", _new({"kinds": [FICTION]}, "Bộ CANARY-PRIVATE"), content_type=JSON
    ).json()
    assert (made["nsfw"], made["item_count"]) == (True, 1)
    [item] = owner.get(f"/api/nsfw/collections/{made['id']}/items").json()
    assert item["entry"]["name"] == "Truyện CANARY-PRIVATE"
    assert owner.get(f"{COLLECTIONS}/{made['id']}").status_code == 404


@pytest.mark.parametrize("with_pin", [False, True])
def test_the_admin_page_saves_the_description_and_not_the_rule(
    owner: Client, with_pin: bool
) -> None:
    if with_pin:
        unlock(owner)
    make_fiction()
    row = make_filled({"kinds": [FICTION]})
    url = f"/admin/collection/collection/{row.pk}/change/"
    page = owner.get(url)
    assert page.status_code == 200
    assert page.context["inline_admin_formsets"] == []
    data = {"name": "Bộ tự đầy", "description": "Mới", **form_token(page)}
    assert owner.post(url, data).status_code == 302
    saved = Collection.objects.get(pk=row.pk)
    assert (saved.description, saved.rule) == ("Mới", row.rule)
    assert not SyncChange.objects.filter(entity="collection.collectionitem").exists()
