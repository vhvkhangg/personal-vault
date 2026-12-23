from datetime import datetime
from typing import Any

import pytest
from django.test import Client

from apps.collection import selectors, services
from apps.collection.models import Collection
from apps.collection.tests.factories import PRIVATE, T0, make_collection
from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.knowledge.tests.factories import make_note
from apps.vault import services as vault
from apps.vault.models import Entry, SyncChange, SyncOperation, Tag
from tests.helpers import form_token, make_owner_client, unlock

LIST = "/admin/collection/collection/"
ADD = f"{LIST}add/"
pytestmark = pytest.mark.django_db


@pytest.fixture(params=["without the PIN", "with the PIN"])
def owner(request: pytest.FixtureRequest) -> Client:
    client = make_owner_client()
    if request.param == "with the PIN":
        unlock(client)
    return client


def _inline(response: Any) -> Any:
    return response.context["inline_admin_formsets"][0].formset


def _data(owner: Client, url: str, *, name: str = "Tuyển tập thử") -> tuple[dict[str, Any], str]:
    response = owner.get(url)
    inline = _inline(response)
    prefix = inline.prefix
    data: dict[str, Any] = {
        field.html_name: field.value() for field in inline.management_form.hidden_fields()
    }
    if url.endswith("/change/"):
        data.update(form_token(response))
    data.update({"name": name, "description": "Mô tả mới"})
    for form in inline.initial_forms:
        for field in form:
            if field.value() is not None and field.name not in ("entry", "DELETE"):
                data[field.html_name] = field.value()
    return data, prefix


def test_admin_add_edit_and_reorder_walkthrough(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Clock:
        def now(self) -> datetime:
            return T0

    monkeypatch.setattr(vault, "clock", Clock())
    story = make_fiction("Truyện A")
    film = make_film("Phim B")
    note = make_note("Ghi chú C")
    page = owner.get(ADD)
    form = page.context["adminform"].form
    assert list(form.fields) == [
        "name",
        "description",
        "tags",
        "favorite",
    ]
    assert form.fields["name"].label == "Tên"
    assert form.fields["description"].widget.attrs["rows"] == 5
    assert len(_inline(page).forms) == 3
    assert "Thêm mục ở dòng trống." in page.content.decode()
    data, prefix = _data(owner, ADD, name="Top truyện cổ trang")
    tag = Tag.objects.get(name="HE")
    data.update(
        {
            "tags": [tag.pk],
            "favorite": "on",
            f"{prefix}-0-entry": story.pk,
            f"{prefix}-0-note": "Hay nhất, đọc lại ba lần",
            f"{prefix}-1-entry": film.pk,
        }
    )
    assert owner.post(ADD, data).status_code == 302
    row = Collection.objects.get()
    created_rev = row.rev
    html = owner.get(LIST).content.decode()
    assert ">Top truyện cổ trang</a>" in html
    assert ">2</td>" in html
    assert ">HE</td>" in html
    assert ">★</td>" in html
    assert ">13/12/2026 15:10</td>" in html
    url = f"{LIST}{row.pk}/change/"
    inline = _inline(owner.get(url))
    assert [f["rank"].value() for f in inline.initial_forms] == [1, 2]
    assert [f.instance.entry_id for f in inline.initial_forms] == [story.pk, film.pk]
    assert all(f.fields["entry"].disabled for f in inline.initial_forms)
    assert "Truyện A (Truyện)" in owner.get(url).content.decode()
    data, prefix = _data(owner, url, name="Top truyện cổ trang")
    data.update(
        {
            "tags": [tag.pk],
            "favorite": "on",
            f"{prefix}-0-DELETE": "on",
            f"{prefix}-1-rank": 1,
            f"{prefix}-2-entry": note.pk,
        }
    )
    removed = inline.initial_forms[0].instance
    assert owner.post(url, data).status_code == 302
    items = selectors.list_items(row.pk, mode=PRIVATE)
    assert [(i.rank, i.entry.id) for i in items] == [(1, film.pk), (2, note.pk)]
    assert Entry.objects.filter(pk=story.pk, deleted_at=None).exists()
    assert all(
        SyncChange.objects.filter(entity="collection.collectionitem", entity_id=i.id).exists()
        for i in items
    )
    assert SyncChange.objects.filter(
        entity="collection.collectionitem",
        entity_id=removed.pk,
        operation=SyncOperation.TOMBSTONE,
    ).exists()
    row.refresh_from_db()
    assert row.updated_at == T0
    assert row.rev == created_rev


def test_admin_order_without_the_pin_is_a_form_error_and_writes_nothing() -> None:
    client = make_owner_client()
    row = make_collection()
    for name in ("Ghi chú A", "Ghi chú B"):
        services.add_item(row.pk, mode=PRIVATE, entry_id=make_note(name).pk)
    url = f"{LIST}{row.pk}/change/"
    data, prefix = _data(client, url)
    new = make_note("Ghi chú C")
    writes = SyncChange.objects.count()
    for moved in (
        {f"{prefix}-1-rank": 1},
        {f"{prefix}-2-entry": new.pk, f"{prefix}-2-rank": 1},
    ):
        refused = client.post(url, {**data, **moved, "description": "Mô tả khác"})
        assert refused.status_code == 200
        assert services.CollectionOrderNeedsPrivateMode.public_message in refused.content.decode()
    assert SyncChange.objects.count() == writes
    unlock(client)
    data, prefix = _data(client, url)
    assert client.post(url, {**data, f"{prefix}-1-rank": 1}).status_code == 302
    assert [i.entry.name for i in selectors.list_items(row.pk, mode=PRIVATE)] == [
        "Ghi chú B", "Ghi chú A",
    ]  # fmt: skip


def test_admin_can_remove_and_add_the_same_entry_in_one_save(owner: Client) -> None:
    row, note = make_collection(), make_note()
    old = services.add_item(row.pk, mode=PRIVATE, entry_id=note.pk, note="Ghi chú cũ")
    url = f"{LIST}{row.pk}/change/"
    data, prefix = _data(owner, url)
    data.update(
        {
            f"{prefix}-0-DELETE": "on",
            f"{prefix}-1-entry": note.pk,
            f"{prefix}-1-note": "Ghi chú mới",
        }
    )
    previous_change = SyncChange.objects.latest("id").pk

    assert owner.post(url, data).status_code == 302
    [new] = selectors.list_items(row.pk, mode=PRIVATE)
    assert new.id != old.pk
    assert (new.entry.id, new.note, new.rank) == (note.pk, "Ghi chú mới", 1)
    assert list(
        SyncChange.objects.filter(entity="collection.collectionitem", pk__gt=previous_change)
        .order_by("id")
        .values_list("entity_id", "operation", "base_rev")
    ) == [
        (old.pk, SyncOperation.TOMBSTONE, old.rev),
        (new.id, SyncOperation.UPSERT, None),
    ]


@pytest.mark.parametrize("saved_duplicate", [False, True])
def test_admin_row_errors_write_nothing(owner: Client, saved_duplicate: bool) -> None:
    row, nested = make_collection(), make_collection("Bộ không hợp lệ")
    note = make_note()
    url = f"{LIST}{row.pk}/change/"
    if saved_duplicate:
        services.add_item(row.pk, mode=PRIVATE, entry_id=note.pk)
    data, prefix = _data(owner, url, name="Tên chưa được đổi")
    data.update(
        {
            f"{prefix}-1-entry": note.pk,
            f"{prefix}-2-entry": nested.pk,
            f"{prefix}-2-rank": 0,
            f"{prefix}-2-note": "x" * 1_001,
        }
    )
    if not saved_duplicate:
        data[f"{prefix}-0-entry"] = note.pk
    before = SyncChange.objects.count()
    response = owner.post(url, data)
    assert response.status_code == 200
    errors = _inline(response).forms
    assert errors[1]["entry"].errors == ["Mục này đã có trong bộ sưu tập."]
    assert errors[1].non_field_errors() == []
    assert errors[2]["entry"].errors == ["Bộ sưu tập không chứa bộ sưu tập khác."]
    assert errors[2]["rank"].errors == ["Thứ tự từ 1 đến 32 767."]
    assert errors[2]["note"].errors == ["Ghi chú của mục dài quá 1 000 ký tự."]
    assert SyncChange.objects.count() == before
    assert selectors.get_collection(row.pk, mode=PRIVATE).description == ""


def test_admin_reports_only_the_invalid_row_when_replacing_an_item(owner: Client) -> None:
    row, note = make_collection(), make_note()
    services.add_item(row.pk, mode=PRIVATE, entry_id=note.pk)
    url = f"{LIST}{row.pk}/change/"
    data, prefix = _data(owner, url)
    data.update(
        {
            f"{prefix}-0-DELETE": "on",
            f"{prefix}-1-entry": note.pk,
            f"{prefix}-2-entry": make_note("Mục khác").pk,
            f"{prefix}-2-rank": 0,
        }
    )
    before = SyncChange.objects.count()

    response = owner.post(url, data)
    assert response.status_code == 200
    formset = _inline(response)
    assert formset.forms[2]["rank"].errors == ["Thứ tự từ 1 đến 32 767."]
    assert not formset.forms[1].errors
    assert not formset.non_form_errors()
    assert SyncChange.objects.count() == before


@pytest.mark.parametrize("change", ["add", "remove", "update"])
def test_admin_rejects_a_stale_form_even_when_the_item_ids_stay_the_same(
    owner: Client, change: str
) -> None:
    row, note = make_collection(), make_note()
    item = services.add_item(row.pk, mode=PRIVATE, entry_id=note.pk, note="Ban đầu")
    url = f"{LIST}{row.pk}/change/"
    data, _ = _data(owner, url, name="Tên cũ của form")
    if change == "add":
        services.add_item(row.pk, mode=PRIVATE, entry_id=make_note("Thêm từ tab khác").pk)
    elif change == "remove":
        services.remove_item(item.pk, mode=PRIVATE)
    else:
        services.update_item(item.pk, mode=PRIVATE, changes={"note": "Từ tab khác"})
    before = SyncChange.objects.count()
    response = owner.post(url, data)
    assert response.status_code == 200
    assert (
        "Các mục vừa thay đổi ở nơi khác. Hãy tải lại trang rồi sửa lại."
        in _inline(response).non_form_errors()
    )
    assert SyncChange.objects.count() == before
    assert selectors.get_collection(row.pk, mode=PRIVATE).description == ""


def test_admin_item_choices_exclude_collections_and_sort_live_entries(owner: Client) -> None:
    make_note("E mẫu")
    make_note("Đ mẫu")
    make_note("D mẫu")
    make_collection("Bộ không được chọn")
    response = owner.get(ADD)
    field = _inline(response).forms[0].fields["entry"]
    assert [label for _, label in field.choices if label.endswith("(Ghi chú)")] == [
        "D mẫu (Ghi chú)",
        "Đ mẫu (Ghi chú)",
        "E mẫu (Ghi chú)",
    ]
    assert all("Bộ không được chọn" not in label for _, label in field.choices)
