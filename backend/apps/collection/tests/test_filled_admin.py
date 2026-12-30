"""The admin pages of a collection that fills itself by conditions
(docs/modules/small-gaps.md → 3. Collections)."""

import json
import re
from datetime import timedelta
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.staticfiles import finders
from django.test import Client

from apps.collection import selectors, services
from apps.collection.models import Collection, CollectionItem
from apps.collection.tests.factories import PRIVATE, T0, make_collection, make_filled
from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.vault import services as vault
from apps.vault.models import EntryName, SyncChange, Tag
from shared.ids import new_id
from tests.helpers import assert_pin_page, form_token, make_owner_client, unlock

LIST = "/admin/collection/collection/"
ADD = f"{LIST}add/"
FICTION, FILM = "fiction.fiction", "film.film"
NO_RULE: dict[str, Any] = {
    "kinds": [], "tags": [], "without_tags": [], "rating_from": None, "favorite": False,
    "statuses": [], "order": "name",
}  # fmt: skip
CONDITIONS = [f"rule_{key}" for key in NO_RULE]
FILLED = {"filling": "by_conditions"}
BY_HAND = {"filling": "by_hand"}

INVALID = "Điều kiện không hợp lệ. Hãy tải lại trang rồi chọn lại."
RATING = "Điểm là số nguyên từ 1 đến 10, hoặc để trống."
PICK_ONE = "Chọn ít nhất một điều kiện."
TOO_MANY = "Mỗi điều kiện chọn được tối đa 50 mục."
BOTH_WAYS = "Một tag không thể vừa phải có vừa không được có."
CHOOSE_FILLED = "Chọn “Tự đầy theo điều kiện” để dùng các điều kiện này."
FILLS_ITSELF = "Bộ này tự đầy theo điều kiện. Sửa điều kiện thay vì thêm mục."
NOTHING_FITS = "Chưa có mục nào hợp điều kiện."
UNREADABLE = "Không đọc được điều kiện của bộ này. Sửa điều kiện để chọn lại."
TAG_NOT_SEEN = (
    "Không thấy một tag của điều kiện nên bộ này đang trống. "
    "Mở NSFW để xem có lại không, hoặc sửa điều kiện."
)
TAG_LEFT_OUT = "Lưu điều kiện mới thì tag không thấy bị bỏ ra, danh sách có thể rộng hơn."
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def _tag(name: str = "HE") -> str:
    return str(Tag.objects.get(name=name).pk)


def _new_tag(name: str) -> str:
    group = Tag.objects.get(name="HE").group_id
    return str(vault.create_tag(group, mode=PRIVATE, name=name).pk)


def _nsfw_tag(name: str = "Tag CANARY-PRIVATE") -> str:
    """A tag on an NSFW entry only: no name of it without the PIN."""
    tag = _new_tag(name)
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    vault.tag_entry(story.pk, Tag.objects.get(pk=tag).pk, mode=PRIVATE, now=T0)
    return tag


def _url(row: Collection) -> str:
    return f"{LIST}{row.pk}/change/"


def _form(page: Any) -> Any:
    return page.context["adminform"].form


def _html(page: Any) -> str:
    return unescape(page.content.decode())


def _sent(client: Client, url: str, **typed: Any) -> dict[str, Any]:
    """What the opened page sends back when nothing but `typed` is changed."""
    page = client.get(url)
    assert page.status_code == 200
    forms = [_form(page)]
    for inline in page.context["inline_admin_formsets"]:
        forms += [inline.formset.management_form, *inline.formset.forms]
    values = {box.html_name: box.value() for form in forms for box in form}
    [mode] = re.findall(r'name="pv_mode" value="(\w+)"', page.content.decode())
    # Not `in (None, False)`: that would drop the 0 of the management form.
    kept = {
        name: value for name, value in values.items() if value is not None and value is not False
    }
    return {**kept, "pv_mode": mode, **typed}


def _shown(form: Any, typed: dict[str, Any]) -> dict[str, Any]:
    """What the boxes of `typed` show, a ticked one as a browser sends it."""
    values = {name: form[name].value() for name in typed}
    return {name: "on" if value is True else value for name, value in values.items()}


def _rows(page: Any) -> list[tuple[str, ...]]:
    """The read-only table: number, address, name, kind."""
    row = re.compile(r'<tr><td>(\d+)</td><td><a href="([^"]+)">([^<]*)</a></td><td>([^<]*)</td>')
    return row.findall(_html(page))


# --- the add page --------------------------------------------------------------------------


def test_the_add_page_asks_how_it_is_filled_then_the_conditions_then_the_items(
    owner: Client,
) -> None:
    page = owner.get(ADD)
    form, html = _form(page), _html(page)
    assert (form["filling"].label, form["filling"].value()) == ("Cách xếp mục", "by_hand")
    assert form.fields["filling"].choices == [
        ("by_hand", "Tự chọn từng mục"),
        ("by_conditions", "Tự đầy theo điều kiện"),
    ]
    assert form.fields["filling"].help_text == (
        "Tạo xong không đổi được. Tự đầy: app tự đưa vào mọi mục hợp điều kiện."
    )
    assert [form[name].label for name in CONDITIONS] == [
        "Loại", "Có đủ các tag", "Không có các tag", "Điểm từ", "Yêu thích", "Trạng thái",
        "Xếp theo",
    ]  # fmt: skip
    assert form["rule_order"].value() == "name"
    assert form.fields["rule_order"].choices == [
        ("name", "Tên"),
        ("rating", "Điểm cao trước"),
        ("newest", "Mới thêm trước"),
    ]
    assert "Bộ sưu tập" not in dict(form.fields["rule_kinds"].choices).values()
    assert dict(form.fields["rule_kinds"].choices)[FICTION] == "Truyện"
    assert dict(form.fields["rule_statuses"].choices)["visited"] == "Đã đến"
    places = [
        html.index(text) for text in ('name="filling"', ">Điều kiện</h2>", 'id="items-group"')
    ]
    assert places == sorted(places)


@pytest.mark.parametrize("with_pin", [False, True])
def test_the_nsfw_box_stands_outside_the_conditions(owner: Client, with_pin: bool) -> None:
    if with_pin:
        unlock(owner)
    for url in (ADD, _url(make_filled({"favorite": True}))):
        *_, (title, options) = owner.get(url).context["adminform"].fieldsets
        assert (title, list(options["fields"])) == ("Điều kiện", CONDITIONS)


def test_the_tag_boxes_are_grouped_as_on_every_form(owner: Client) -> None:
    form = _form(owner.get(ADD))
    for name in ("rule_tags", "rule_without_tags"):
        assert form.fields[name].choices == form.fields["tags"].choices
        assert "Kết thúc" in dict(form.fields[name].choices)


def test_a_collection_that_fills_itself_is_made_on_the_add_page(owner: Client) -> None:
    fits = make_fiction("Truyện hay")
    vault.tag_entry(fits.pk, Tag.objects.get(name="HE").pk, mode=PRIVATE, now=T0)
    vault.set_rating(fits.pk, mode=PRIVATE, rating=9, now=T0)
    make_fiction("Truyện chưa chấm")
    typed = {
        **FILLED, "name": "Truyện HE hay", "rule_kinds": [FICTION], "rule_tags": [_tag()],
        "rule_rating_from": "8",
    }  # fmt: skip
    assert owner.post(ADD, _sent(owner, ADD, **typed)).status_code == 302
    row = Collection.objects.get()
    assert row.rule == {**NO_RULE, "kinds": [FICTION], "tags": [_tag()], "rating_from": 8}
    listed = _html(owner.get(LIST))
    assert ">Truyện HE hay</a>" in listed
    assert '<td class="field-item_count">1</td>' in listed
    page = owner.get(_url(row))
    assert _rows(page) == [
        ("1", f"/admin/fiction/fiction/{fits.pk}/change/", "Truyện hay", "Truyện")
    ]


@pytest.mark.parametrize(
    ("key", "typed", "stored"),
    [
        ("kinds", [FILM, FICTION], [FICTION, FILM]),
        ("tags", ["HE"], ["HE"]),
        ("without_tags", ["HE"], ["HE"]),
        ("rating_from", "10", 10),
        ("favorite", "on", True),
        ("statuses", ["visited", "done"], ["done", "visited"]),
    ],
)
def test_each_condition_reaches_the_rule(owner: Client, key: str, typed: Any, stored: Any) -> None:
    if "tags" in key:
        typed = stored = [_tag()]
    data = _sent(owner, ADD, name="Bộ", **FILLED, **{f"rule_{key}": typed, "rule_order": "newest"})
    assert owner.post(ADD, data).status_code == 302
    assert Collection.objects.get().rule == {**NO_RULE, key: stored, "order": "newest"}


def test_every_refusal_stands_at_its_own_box_and_keeps_what_was_typed(owner: Client) -> None:
    tag = _tag()
    before = SyncChange.objects.count()
    cases: list[tuple[dict[str, Any], dict[str, list[str]]]] = [
        ({}, {"rule_kinds": [PICK_ONE]}),
        ({"rule_order": "rating"}, {"rule_kinds": [PICK_ONE]}),
        ({"rule_kinds": ["collection.collection"]}, {"rule_kinds": [INVALID]}),
        ({"rule_statuses": ["finished"]}, {"rule_statuses": [INVALID]}),
        ({"rule_tags": [str(new_id())]}, {"rule_tags": [INVALID]}),
        ({"rule_without_tags": ["HE"]}, {"rule_without_tags": [INVALID]}),
        ({"rule_order": "rank", "rule_favorite": "on"}, {"rule_order": [INVALID]}),
        ({"rule_rating_from": "11"}, {"rule_rating_from": [RATING]}),
        ({"rule_rating_from": "0"}, {"rule_rating_from": [RATING]}),
        ({"rule_rating_from": "7.5"}, {"rule_rating_from": [RATING]}),
        (
            {"rule_tags": [tag], "rule_without_tags": [tag]},
            {"rule_without_tags": [BOTH_WAYS]},
        ),
        (  # two mistakes, each at its own box
            {"rule_rating_from": "tám", "rule_statuses": ["finished"]},
            {"rule_rating_from": [RATING], "rule_statuses": [INVALID]},
        ),
    ]
    for typed, errors in cases:
        page = owner.post(ADD, _sent(owner, ADD, name="Bộ đang làm", **FILLED, **typed))
        assert page.status_code == 200, typed
        form = _form(page)
        assert form.errors == errors, typed
        assert (form["name"].value(), form["filling"].value()) == ("Bộ đang làm", "by_conditions")
        assert _shown(form, typed) == typed
    assert not Collection.objects.exists()
    assert SyncChange.objects.count() == before


def test_a_rating_that_is_no_number_reaches_the_server_and_is_refused(owner: Client) -> None:
    """A number box sends "8-10" as nothing, and the list would be wider without a word."""
    make_fiction("Truyện A")
    row = make_filled({"kinds": [FICTION], "rating_from": 8})
    before = SyncChange.objects.count()
    for url in (ADD, _url(row)):
        [box] = re.findall(r'<input[^>]*name="rule_rating_from"[^>]*>', _html(owner.get(url)))
        for attribute in ('type="text"', 'inputmode="numeric"', 'autocomplete="off"'):
            assert attribute in box
        typed = {"name": "Bộ", "rule_kinds": [FICTION], "rule_rating_from": "8-10"}
        choice = FILLED if url == ADD else {}
        page = owner.post(url, _sent(owner, url, **choice, **typed))
        assert page.status_code == 200
        assert _form(page).errors == {"rule_rating_from": [RATING]}
        assert re.search(r'name="rule_rating_from" value="8-10"', _html(page))
    assert [(one.pk, one.rule) for one in Collection.objects.all()] == [(row.pk, row.rule)]
    assert SyncChange.objects.count() == before


def test_more_than_50_tags_are_refused_at_their_box(owner: Client) -> None:
    tags = [_new_tag(f"Tag thử {number}") for number in range(51)]
    data = _sent(owner, ADD, name="Bộ", **FILLED, rule_without_tags=tags)
    assert _form(owner.post(ADD, data)).errors == {"rule_without_tags": [TOO_MANY]}
    data["rule_without_tags"] = tags[:50]
    assert owner.post(ADD, data).status_code == 302


@pytest.mark.parametrize(
    "typed",
    [
        {"rule_kinds": [FICTION]},
        {"rule_rating_from": "8"},
        {"rule_favorite": "on"},
        {"rule_order": "rating"},
    ],
)
def test_conditions_typed_for_one_filled_by_hand_are_refused(
    owner: Client, typed: dict[str, Any]
) -> None:
    data = _sent(owner, ADD, name="Bộ", **typed)
    for filling in (BY_HAND, {"filling": ""}):
        page = owner.post(ADD, {**data, **filling})
        assert _form(page).errors == {"filling": [CHOOSE_FILLED]}
        assert _shown(_form(page), typed) == typed
    assert not Collection.objects.exists()


@pytest.mark.parametrize("row", [{"entry": True}, {"note": "Hay"}, {"rank": "1"}])
@pytest.mark.parametrize("conditions", [{"rule_favorite": "on"}, {}])
def test_items_picked_for_one_that_fills_itself_are_refused(
    owner: Client, row: dict[str, Any], conditions: dict[str, Any]
) -> None:
    story = make_fiction("Truyện A")
    before = SyncChange.objects.count()
    typed = {f"items-1-{key}": story.pk if key == "entry" else row[key] for key in row}
    page = owner.post(ADD, _sent(owner, ADD, name="Bộ", **FILLED, **conditions, **typed))
    assert page.status_code == 200
    [inline] = page.context["inline_admin_formsets"]
    assert inline.formset.non_form_errors() == [FILLS_ITSELF]
    assert {name: str(inline.formset.forms[1][name].value()) for name in row} == {
        name: str(story.pk) if name == "entry" else row[name] for name in row
    }
    assert not Collection.objects.exists()
    assert SyncChange.objects.count() == before


def test_the_page_sends_only_its_own_part_with_the_script(owner: Client) -> None:
    """The script disables the boxes of the other part, so they are not in what is sent."""
    story = make_fiction("Truyện A")
    page = _sent(owner, ADD, name="Bộ")
    by_hand = {name: value for name, value in page.items() if name not in CONDITIONS}
    assert owner.post(ADD, {**by_hand, "items-0-entry": story.pk}).status_code == 302
    row = Collection.objects.get()
    assert row.rule is None
    assert [item.entry.id for item in selectors.list_items(row.pk, mode=PRIVATE)] == [story.pk]
    itself = {
        name: value
        for name, value in page.items()
        if not re.fullmatch(r"items-\d+-(rank|entry|note)", name)
    }
    itself |= {**FILLED, "rule_kinds": [FICTION]}
    assert owner.post(ADD, itself).status_code == 302
    assert Collection.objects.filter(rule__isnull=False).count() == 1
    assert CollectionItem.objects.count() == 1


def test_the_script_is_a_static_file_of_the_add_page_alone(owner: Client) -> None:
    html = _html(owner.get(ADD))
    path = finders.find("collection/filling.js")
    assert isinstance(path, str)
    script = Path(path).read_text(encoding="utf-8")
    assert re.search(r'<script src="[^"]*collection/filling\.js"></script>', html)
    for hook in ("filled-conditions", "items-group", "by_conditions", 'name="filling"'):
        assert hook in html, hook
        assert hook in script, hook
    assert ':not([type="hidden"])' in script  # the management fields are always sent
    for tag in re.findall(r"<script[^>]*>", html):
        assert " src=" in tag
    assert not re.search(r"\son(click|change|load)=", html)
    # Without the script nothing is hidden or disabled.
    assert not re.search(r"<fieldset[^>]*filled-conditions[^>]*(hidden|disabled)", html)
    for row in (make_collection(), make_filled({"favorite": True})):
        assert "filling.js" not in _html(owner.get(_url(row)))


def test_the_script_finds_the_part_a_refusal_is_about(owner: Client) -> None:
    """It must not hide that part when the refused page loads: its boxes would not be sent."""
    path = finders.find("collection/filling.js")
    assert isinstance(path, str)
    script = Path(path).read_text(encoding="utf-8")
    assert "items.querySelector('.errorlist')" in script
    assert "conditions.querySelector('.errorlist')" in script
    assert "document.querySelector('.field-filling .errorlist')" in script

    refused = _sent(owner, ADD, name="Bộ", **FILLED, rule_favorite="on")
    html = _html(owner.post(ADD, {**refused, "items-0-note": "Hay"}))
    assert '<ul class="errorlist' in html[html.index('id="items-group"') :]
    # The refusal of conditions with "by hand" stands at the choice, outside their part.
    html = _html(owner.post(ADD, _sent(owner, ADD, name="Bộ", rule_favorite="on")))
    start = re.search(r'<div class="form-row[^"]* field-filling"', html)
    assert start
    row = html[start.start() : html.index(">Điều kiện</h2>")]
    assert '<ul class="errorlist' in row
    assert CHOOSE_FILLED in row


# --- the edit page: the choice and the conditions ------------------------------------------


def test_the_edit_page_shows_the_choice_as_text(owner: Client) -> None:
    for row, choice, conditions in (
        (make_collection(), "Tự chọn từng mục", False),
        (make_filled({"favorite": True}), "Tự đầy theo điều kiện", True),
    ):
        page = owner.get(_url(row))
        html = _html(page)
        assert f'<div class="readonly">{choice}</div>' in html
        assert "Cách xếp mục" in html
        assert 'name="filling"' not in html
        assert (">Điều kiện</h2>" in html) is conditions
        assert len(page.context["inline_admin_formsets"]) == int(not conditions)


def test_a_hand_made_post_does_not_change_how_it_is_filled(owner: Client) -> None:
    story = make_fiction("Truyện A")
    by_hand, itself = make_collection(), make_filled({"favorite": True})
    data = _sent(owner, _url(by_hand), **FILLED, rule_kinds=[FICTION])
    assert owner.post(_url(by_hand), data).status_code == 302
    more = {
        "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "0", "items-0-entry": str(story.pk),
    }  # fmt: skip
    data = _sent(owner, _url(itself), **BY_HAND, **more)
    assert owner.post(_url(itself), data).status_code == 302
    by_hand.refresh_from_db()
    itself.refresh_from_db()
    assert (by_hand.rule, itself.rule) == (None, {**NO_RULE, "favorite": True})
    assert not CollectionItem.objects.exists()


def test_the_edit_page_shows_the_stored_conditions(owner: Client) -> None:
    rule = {
        "kinds": [FICTION], "tags": [_tag("HE")], "without_tags": [_tag("Cổ Trang")],
        "rating_from": 8, "favorite": True, "statuses": ["done"], "order": "rating",
    }  # fmt: skip
    form = _form(owner.get(_url(make_filled(rule))))
    assert {key: form[f"rule_{key}"].value() for key in rule} == rule


@pytest.mark.parametrize("with_pin", [False, True])
def test_a_save_without_a_new_condition_does_not_write_the_rule(
    owner: Client, with_pin: bool
) -> None:
    gone, hidden = _new_tag("Tag sắp xóa"), _nsfw_tag()
    rows = [
        make_filled({"kinds": [FICTION], "order": "newest"}),
        make_filled({"kinds": [FICTION], "tags": [gone]}),
        make_filled({"without_tags": [hidden]}),
        make_filled({"tags": [_tag()], "without_tags": [gone, hidden]}),
    ]
    vault.delete_tag(Tag.objects.get(pk=gone).pk, mode=PRIVATE)
    if with_pin:
        unlock(owner)
    for row in rows:
        data = _sent(owner, _url(row), description="Mô tả mới")
        assert owner.post(_url(row), data).status_code == 302
        saved = Collection.objects.get(pk=row.pk)
        assert (saved.description, saved.rule) == ("Mô tả mới", row.rule)
    assert not SyncChange.objects.filter(entity="collection.collectionitem").exists()


def test_one_new_condition_writes_the_whole_rule_without_the_tag_not_seen(owner: Client) -> None:
    hidden = _nsfw_tag()
    row = make_filled({"kinds": [FICTION], "tags": [_tag(), hidden], "order": "rating"})
    page = owner.get(_url(row))
    assert TAG_LEFT_OUT in _html(page)
    data = _sent(owner, _url(row), rule_rating_from="5")
    assert owner.post(_url(row), data).status_code == 302
    row.refresh_from_db()
    assert row.rule == {
        **NO_RULE, "kinds": [FICTION], "tags": [_tag()], "rating_from": 5, "order": "rating",
    }  # fmt: skip
    assert TAG_LEFT_OUT not in _html(owner.get(_url(row)))


def test_a_condition_taken_out_leaves_the_others(owner: Client) -> None:
    row = make_filled({"kinds": [FICTION], "rating_from": 8, "favorite": True})
    data = _sent(owner, _url(row), rule_rating_from="")
    del data["rule_favorite"]
    assert owner.post(_url(row), data).status_code == 302
    row.refresh_from_db()
    assert row.rule == {**NO_RULE, "kinds": [FICTION]}


def test_the_last_condition_cannot_be_taken_out(owner: Client) -> None:
    row = make_filled({"rating_from": 8})
    page = owner.post(_url(row), _sent(owner, _url(row), description="x", rule_rating_from=""))
    assert _form(page).errors == {"rule_kinds": [PICK_ONE]}
    saved = Collection.objects.get(pk=row.pk)
    assert (saved.rule, saved.description) == (row.rule, "")


def test_a_refused_edit_keeps_what_was_typed_and_the_list_as_it_is(owner: Client) -> None:
    make_fiction("Truyện A")
    row = make_filled({"kinds": [FICTION]})
    data = _sent(owner, _url(row), rule_kinds=[FILM], rule_rating_from="12")
    page = owner.post(_url(row), data)
    form = _form(page)
    assert form.errors == {"rule_rating_from": [RATING]}
    assert (form["rule_kinds"].value(), form["rule_rating_from"].value()) == ([FILM], "12")
    assert [name for _, _, name, _ in _rows(page)] == ["Truyện A"]


# --- the edit page: the read-only table ----------------------------------------------------


def test_the_table_lists_the_entries_in_order_with_links(owner: Client) -> None:
    make_fiction("Truyện B")
    make_fiction("Truyện A")
    make_film("Phim C")
    page = owner.get(_url(make_filled({"kinds": [FICTION, FILM]})))
    assert [(rank, name, kind) for rank, _, name, kind in _rows(page)] == [
        ("1", "Phim C", "Phim"),
        ("2", "Truyện A", "Truyện"),
        ("3", "Truyện B", "Truyện"),
    ]
    for _, address, name, _ in _rows(page):
        opened = owner.get(address)
        assert opened.status_code == 200
        assert EntryName.objects.filter(entry_id=opened.context["original"].pk, text=name).exists()
    html = _html(page)
    assert ">Các mục</h2>" in html
    for column in ("Thứ tự", "Mục", "Loại"):
        assert f"<th>{column}</th>" in html
    assert NOTHING_FITS not in html
    assert "mục nữa." not in html


@pytest.mark.parametrize(("entries", "more"), [(200, None), (203, "Còn 3 mục nữa.")])
def test_the_table_stops_after_200(owner: Client, entries: int, more: str | None) -> None:
    for number in range(entries):
        make_fiction(f"Truyện {number:03}")
    page = owner.get(_url(make_filled({"kinds": [FICTION]})))
    rows = _rows(page)
    assert (len(rows), rows[-1][0], rows[-1][2]) == (200, "200", "Truyện 199")
    assert re.findall(r"Còn \d+ mục nữa\.", _html(page)) == ([more] if more else [])


def test_an_empty_list_says_so(owner: Client) -> None:
    html = _html(owner.get(_url(make_filled({"kinds": [FICTION]}))))
    assert html.count(NOTHING_FITS) == 1
    for text in (TAG_NOT_SEEN, TAG_LEFT_OUT, UNREADABLE):
        assert text not in html


@pytest.mark.parametrize("why", ["hidden", "deleted"])
def test_a_tag_not_seen_is_said_in_the_same_words_and_never_named(owner: Client, why: str) -> None:
    make_fiction("Truyện A")
    tag = _nsfw_tag("Tag CANARY-PRIVATE")
    row = make_filled({"kinds": [FICTION], "without_tags": [tag]})
    if why == "deleted":
        vault.delete_tag(Tag.objects.get(pk=tag).pk, mode=PRIVATE)
    page = owner.get(_url(row))
    html = _html(page)
    assert _rows(page) == []
    assert (html.count(TAG_NOT_SEEN), html.count(TAG_LEFT_OUT)) == (1, 1)
    places = [html.index(text) for text in (">Điều kiện</h2>", TAG_LEFT_OUT, "Loại", TAG_NOT_SEEN)]
    assert places == sorted(places)
    for text in (NOTHING_FITS, UNREADABLE, "CANARY-PRIVATE", tag):
        assert text not in html
    unlock(owner)
    page = owner.get(_url(row))
    assert (TAG_NOT_SEEN in _html(page)) is (why == "deleted")
    assert len(_rows(page)) == int(why == "hidden")


def test_a_rule_that_cannot_be_read_is_replaced_only_by_a_new_one(owner: Client) -> None:
    make_fiction("Truyện A")
    row = make_filled({"kinds": [FICTION]})
    unknown = {**NO_RULE, "kinds": [FICTION], "country": "VN"}
    Collection.objects.filter(pk=row.pk).update(rule=unknown)
    page = owner.get(_url(row))
    html = _html(page)
    assert (html.count(UNREADABLE), _rows(page)) == (1, [])
    for text in (TAG_NOT_SEEN, TAG_LEFT_OUT, NOTHING_FITS):
        assert text not in html
    form = _form(page)
    assert {key: form[f"rule_{key}"].value() for key in NO_RULE} == NO_RULE

    assert owner.post(_url(row), _sent(owner, _url(row), description="Mới")).status_code == 302
    saved = Collection.objects.get(pk=row.pk)
    assert (saved.description, saved.rule) == ("Mới", unknown)
    assert owner.post(_url(row), _sent(owner, _url(row), rule_favorite="on")).status_code == 302
    assert Collection.objects.get(pk=row.pk).rule == {**NO_RULE, "favorite": True}


def test_a_page_opened_before_the_rule_changed_elsewhere_saves_nothing(owner: Client) -> None:
    row = make_filled({"kinds": [FICTION]})
    data = _sent(owner, _url(row), description="Cũ", rule_kinds=[FILM])
    services.update_collection(
        row.pk, mode=PRIVATE, now=T0 + timedelta(days=1), changes={"rule": {"favorite": True}}
    )
    assert owner.post(_url(row), data).status_code == 200
    saved = Collection.objects.get(pk=row.pk)
    assert (saved.description, saved.rule) == ("", {**NO_RULE, "favorite": True})


def test_a_tag_seen_again_since_the_page_opened_is_not_dropped(owner: Client) -> None:
    """The page had no box for it, so it would look like one just unticked."""
    tag = _nsfw_tag()
    row = make_filled({"kinds": [FICTION], "tags": [tag]})
    data = _sent(owner, _url(row), description="Mô tả mới")
    vault.tag_entry(make_fiction().pk, Tag.objects.get(pk=tag).pk, mode=PRIVATE, now=T0)
    assert owner.post(_url(row), data).status_code == 200
    saved = Collection.objects.get(pk=row.pk)
    assert (saved.description, saved.rule) == ("", row.rule)
    data = _sent(owner, _url(row), description="Mô tả mới")
    assert owner.post(_url(row), data).status_code == 302
    assert Collection.objects.get(pk=row.pk).rule == row.rule


# --- marks ----------------------------------------------------------------------------------


def test_each_mark_lists_only_its_own_entries_with_the_pin_too(owner: Client) -> None:
    make_fiction("Truyện thường")
    make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    normal = make_filled({"kinds": [FICTION]})
    marked = make_filled({"kinds": [FICTION]}, "Bộ CANARY-PRIVATE", nsfw=True)
    without_pin = _rows(owner.get(_url(normal)))
    assert owner.get(_url(marked)).status_code == 302
    unlock(owner)
    assert _rows(owner.get(_url(normal))) == without_pin
    assert [name for _, _, name, _ in without_pin] == ["Truyện thường"]
    assert [name for _, _, name, _ in _rows(owner.get(_url(marked)))] == ["Truyện CANARY-PRIVATE"]


def test_a_tag_of_nsfw_entries_only_is_offered_with_the_pin_alone(owner: Client) -> None:
    tag = _nsfw_tag()
    row = make_filled({"kinds": [FICTION]})
    for with_pin in (False, True):
        if with_pin:
            unlock(owner)
        for url in (ADD, _url(row)):
            html = _html(owner.get(url))
            assert ("Tag CANARY-PRIVATE" in html, tag in html) == (with_pin, with_pin)


def test_the_mark_and_the_conditions_are_saved_together(owner: Client) -> None:
    make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    unlock(owner)
    data = _sent(
        owner, ADD, name="Bộ CANARY-PRIVATE", nsfw="on", **FILLED, rule_kinds=[FICTION]
    )  # fmt: skip
    assert owner.post(ADD, data).status_code == 302
    row = Collection.objects.get()
    assert (row.nsfw, len(_rows(owner.get(_url(row))))) == (True, 1)
    data = _sent(owner, _url(row))
    del data["nsfw"]  # it holds no item, so the mark changes at any time
    assert owner.post(_url(row), data).status_code == 302
    assert Collection.objects.get().nsfw is False


@pytest.mark.parametrize("page", ["add", "edit"])
def test_a_page_made_with_the_pin_and_sent_after_the_lock_saves_nothing(
    owner: Client, page: str
) -> None:
    tag = _nsfw_tag()
    row = make_filled({"kinds": [FICTION]})
    url = ADD if page == "add" else _url(row)
    unlock(owner)
    extra: dict[str, Any] = {"name": "Bộ", **FILLED} if page == "add" else {}
    data = _sent(owner, url, rule_without_tags=[tag], **extra)
    owner.post("/privacy/lock/")
    assert_pin_page(owner.post(url, data), back_to=url)
    assert [(one.pk, one.rule) for one in Collection.objects.all()] == [(row.pk, row.rule)]


def test_a_page_made_without_the_pin_and_sent_with_it_keeps_the_rule(owner: Client) -> None:
    row = make_filled({"kinds": [FICTION], "tags": [_tag()], "without_tags": [_nsfw_tag()]})
    data = _sent(owner, _url(row), description="Mô tả mới")
    unlock(owner)
    assert owner.post(_url(row), data).status_code == 302
    saved = Collection.objects.get(pk=row.pk)
    assert (saved.description, saved.rule) == ("Mô tả mới", row.rule)


def test_the_change_history_names_only_the_boxes(owner: Client) -> None:
    row = make_filled({"kinds": [FICTION]})
    data = _sent(owner, _url(row), rule_tags=[_tag()])
    assert owner.post(_url(row), data).status_code == 302
    message = LogEntry.objects.get(object_id=str(row.pk)).change_message
    assert json.loads(message) == [{"changed": {"fields": ["Có đủ các tag"]}}]


def test_the_token_of_the_edit_page_is_still_asked(owner: Client) -> None:
    row = make_filled({"kinds": [FICTION]})
    data = _sent(owner, _url(row), rule_favorite="on")
    assert form_token(owner.get(_url(row))).items() <= data.items()
    assert owner.post(_url(row), {**data, "pv_state": ""}).status_code == 200
    assert Collection.objects.get().rule == row.rule
