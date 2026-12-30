"""Read marks on the Bài mới page (docs/modules/small-gaps.md → 5. Feeds)."""

import re
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from apps.feed import selectors, services
from apps.feed.adapters import FetchAnswer
from apps.feed.models import Item, Source
from apps.feed.tests.factories import FEED_URL, T0, FakeFetcher, rss, rss_item, source
from apps.vault import services as vault
from apps.vault.tests.factories import force_nsfw
from shared.privacy import PrivacyMode
from tests.helpers import (
    FakeClock,
    assert_pin_page,
    lock_in_another_tab,
    make_owner_client,
    unlock,
)

ITEMS = "/admin/feed/item/"
MARK_ALL = "Đánh dấu tất cả đã đọc"
NONE_UNREAD = (
    "Không còn bài nào chưa đọc. Chọn “Tất cả” để xem lại, hoặc bấm Lấy bài mới từ mọi nguồn."
)
NO_ARTICLES = "0 bài mới. Thêm nguồn tin rồi bấm Lấy bài mới từ mọi nguồn."
NOTHING_TO_MARK = "Không có bài nào cần đánh dấu."
PUBLIC = PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Client:
    monkeypatch.setattr(vault, "clock", FakeClock(T0))
    return make_owner_client()


def fetch(feed: Source, *items: str) -> None:
    answer = FakeFetcher({feed.url: FetchAnswer(200, rss(*items))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=answer)


def news(key: str, title: str = "") -> str:
    return rss_item(key, title=title or f"Tin {key}", url=f"https://example.test/{key}")


def pk(key: str) -> UUID:
    return Item.objects.get(key=key).pk


def mark(*keys: str) -> None:
    services.mark_items([pk(key) for key in keys], mode=PUBLIC, read=True, now=T0)


def read_keys() -> set[str]:
    return set(selectors.list_items(mode=PUBLIC, read=True).values_list("key", flat=True))


def keys(page: Any) -> set[str]:
    return {row.key for row in page.context["cl"].result_list}


def choices(page: Any) -> dict[str, dict[str, Any]]:
    spec = page.context["cl"].filter_specs[0]
    assert spec.title == "đã đọc"
    return {str(choice["display"]): choice for choice in spec.choices(page.context["cl"])}


def chosen(page: Any) -> list[str]:
    return [name for name, choice in choices(page).items() if choice["selected"]]


def search(client: Client, text: str, query: str = "") -> Any:
    return client.post(f"{ITEMS}{query}", {"_feed_search": "1", "search": text}, follow=True)


def mark_all_form(page: Any) -> tuple[str, dict[str, str]]:
    """The address and the fields of the button's form, as the page holds them."""
    html = page.content.decode()
    form = re.search(rf'<form method="post" action="([^"]*mark-read/[^"]*)">(.*?){MARK_ALL}', html,
                     re.DOTALL)  # fmt: skip
    assert form, "no button"
    fields = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form.group(2)))
    return form.group(1).replace("&amp;", "&"), fields


def press(client: Client, page: Any) -> Any:
    address, fields = mark_all_form(page)
    return client.post(address, fields, follow=True)


def act(client: Client, action: str, *ticked: str, query: str = "", **form: str) -> Any:
    data = {"action": action, "_selected_action": [str(pk(key)) for key in ticked], **form}
    return client.post(f"{ITEMS}{query}", data, follow=True)


# --- the filter --------------------------------------------------------------------------


def test_the_page_opens_with_unread_articles_and_every_choice_has_its_address(
    owner: Client,
) -> None:
    fetch(source(), news("one"), news("two"), news("three"))
    mark("one")
    page = owner.get(ITEMS)
    assert keys(page) == {"two", "three"}
    assert list(choices(page)) == ["Chưa đọc", "Đã đọc", "Tất cả"]
    assert chosen(page) == ["Chưa đọc"]
    for name, value, expected in (
        ("Chưa đọc", "chua", {"two", "three"}),
        ("Đã đọc", "roi", {"one"}),
        ("Tất cả", "tat-ca", {"one", "two", "three"}),
    ):
        assert choices(page)[name]["query_string"] == f"?da-doc={value}"
        opened = owner.get(ITEMS, {"da-doc": value})
        assert (keys(opened), chosen(opened)) == (expected, [name])
    for unknown in ("khac", ""):
        opened = owner.get(ITEMS, {"da-doc": unknown})
        assert (keys(opened), chosen(opened)) == (set(), [])


def test_counts_beside_the_choices_leave_the_choice_in_force(owner: Client) -> None:
    fetch(source(), news("one"), news("two"), news("three"))
    mark("one")
    page = owner.get(ITEMS, {"_facets": "True"})
    assert keys(page) == {"two", "three"}
    assert list(choices(page)) == ["Chưa đọc (2)", "Đã đọc (1)", "Tất cả (3)"]
    assert chosen(page) == ["Chưa đọc (2)"]


def test_a_search_looks_through_all_unless_a_choice_is_made(owner: Client) -> None:
    fetch(source(), news("one", "Bão một"), news("two", "Bão hai"), news("three"))
    mark("one")
    found = search(owner, "bão")
    assert (keys(found), chosen(found)) == ({"one", "two"}, ["Tất cả"])
    unread = owner.get(ITEMS, {"da-doc": "chua"})
    assert (keys(unread), chosen(unread)) == ({"two"}, ["Chưa đọc"])
    cleared = search(owner, "")
    assert (keys(cleared), chosen(cleared)) == ({"two", "three"}, ["Chưa đọc"])


def test_the_read_column_shows_the_mark(owner: Client) -> None:
    fetch(source(), news("one"), news("two"))
    mark("one")
    html = owner.get(ITEMS, {"da-doc": "tat-ca"}).content.decode()
    assert html.count('<td class="field-read_mark">✓</td>') == 1
    assert html.count('<td class="field-read_mark"></td>') == 1


def test_an_empty_list_says_whether_all_is_read_or_nothing_was_fetched(owner: Client) -> None:
    empty = owner.get(ITEMS).content.decode()
    assert NO_ARTICLES in empty
    assert NONE_UNREAD not in empty
    assert MARK_ALL not in empty
    fetch(source(), news("one"))
    page = owner.get(ITEMS).content.decode()
    assert NONE_UNREAD not in page
    assert NO_ARTICLES not in page
    mark("one")
    page = owner.get(ITEMS).content.decode()
    assert NONE_UNREAD in page
    assert NO_ARTICLES not in page
    assert MARK_ALL not in page
    assert NONE_UNREAD in owner.get(ITEMS, {"da-doc": "chua"}).content.decode()
    assert NONE_UNREAD not in owner.get(ITEMS, {"da-doc": "tat-ca"}).content.decode()


@pytest.mark.parametrize("narrowed_by", ["date", "source", "search"])
def test_a_narrowed_empty_list_does_not_say_that_all_is_read(
    owner: Client, narrowed_by: str
) -> None:
    feed, empty = source(), source(url=f"{FEED_URL}/empty", name="Nguồn trống")
    fetch(feed, news("one"))
    Item.objects.update(sort_at=T0 - timedelta(days=1))
    query = {"da-doc": "chua"}
    if narrowed_by == "date":
        query["ngay-dang"] = "today"
    elif narrowed_by == "source":
        query["nguon"] = str(empty.pk)
    else:
        search(owner, "không có cụm này")
    page = owner.get(ITEMS, query)
    assert (keys(page), chosen(page)) == (set(), ["Chưa đọc"])
    html = page.content.decode()
    assert NONE_UNREAD not in html
    assert NO_ARTICLES not in html
    assert "0 bài mới" in html


def test_a_source_page_says_how_many_are_unread(owner: Client) -> None:
    feed = source()
    fetch(feed, news("one"), news("two"), news("three"))
    mark("one")
    for path in ("/admin/feed/source/", f"/admin/feed/source/{feed.pk}/change/"):
        assert "2 chưa đọc / 3" in owner.get(path).content.decode()


# --- the actions -------------------------------------------------------------------------


def test_actions_mark_the_ticked_articles_both_ways(owner: Client) -> None:
    fetch(source(), news("one"), news("two"), news("three"))
    page = act(owner, "mark_read", "one", "two", "three")
    assert "Đã đánh dấu 3 bài là đã đọc." in page.content.decode()
    page = act(owner, "mark_unread", "one", "two", query="?da-doc=roi")
    assert "Đã đánh dấu 2 bài là chưa đọc." in page.content.decode()
    assert read_keys() == {"three"}
    page = act(owner, "mark_read", "three", query="?da-doc=tat-ca")
    assert NOTHING_TO_MARK in page.content.decode()


def test_an_article_opened_from_the_page_can_still_be_ticked(owner: Client) -> None:
    """Opening it took it off the unread list on the server, but its row is still on screen."""
    fetch(source(), news("one"), news("two"))
    mark("one")
    assert "Đã lưu 1 bài." in act(owner, "save_selected", "one").content.decode()
    page = act(owner, "mark_unread", "one")
    assert "Đã đánh dấu 1 bài là chưa đọc." in page.content.decode()
    assert read_keys() == set()


def test_an_action_on_the_whole_list_keeps_to_the_search_of_its_page(owner: Client) -> None:
    fetch(source(), news("one", "Bão một"), news("two", "Bão hai"), news("three"))
    page = search(owner, "bão")
    held = re.search(r'id="changelist-form".*?name="page_search" value="([^"]*)"',
                     page.content.decode(), re.DOTALL)  # fmt: skip
    assert held
    assert held.group(1) == "bão"
    cache.clear()  # the ten minutes are over
    act(owner, "mark_read", "one", select_across="1", page_search=held.group(1))
    assert read_keys() == {"one", "two"}


def test_an_action_on_the_whole_list_may_take_more_than_one_marking_holds(owner: Client) -> None:
    feed = source()
    fetch(feed, news("one"))
    Item.objects.bulk_create(
        Item(
            source=feed, key=f"more-{index}", title=f"Tin {index}", first_seen_at=T0,
            last_seen_at=T0, sort_at=T0,
        )
        for index in range(1000)
    )  # fmt: skip
    page = act(owner, "mark_read", "one", select_across="1")
    assert "Đã đánh dấu 1001 bài là đã đọc." in page.content.decode()


def test_a_page_past_the_end_shows_the_first_one_with_its_filters(owner: Client) -> None:
    """Reading shortens the list: an action on its last page must not be lost with the page."""
    feed = source()
    fetch(feed, *(news(f"k{index}") for index in range(205)))
    query = f"?nguon={feed.pk}&p=3"
    last = list(owner.get(f"{ITEMS}{query}").context["cl"].result_list)
    assert len(last) == 5
    mark(*(f"k{index}" for index in range(205) if f"k{index}" not in {row.key for row in last}))
    page = act(owner, "save_selected", last[0].key, query=query)
    assert "Đã lưu 1 bài." in page.content.decode()
    assert page.redirect_chain == [(f"{ITEMS}{query}", 302)]
    fetch(feed, *(news(f"n{index}") for index in range(120)))
    page = owner.get(f"{ITEMS}{query}")
    assert page.status_code == 200
    assert page.context["cl"].page_num == 1
    assert len(page.context["cl"].result_list) == 100


# --- "Đánh dấu tất cả đã đọc" ------------------------------------------------------------


def test_the_button_marks_the_whole_list_over_its_pages_and_comes_back(owner: Client) -> None:
    feed, other = source(), source(url=f"{FEED_URL}/other", name="Nguồn khác")
    fetch(feed, *(news(f"k{index}") for index in range(130)))
    fetch(other, news("other"))
    query = f"?nguon={feed.pk}&p=2"
    page = press(owner, owner.get(f"{ITEMS}{query}"))
    assert page.redirect_chain == [(f"{ITEMS}?nguon={feed.pk}", 302)]
    html = page.content.decode()
    assert "Đã đánh dấu 130 bài là đã đọc." in html
    assert keys(page) == set()
    assert NONE_UNREAD not in html  # the other source still has one
    assert "other" not in read_keys()


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, {"old", "today", "read"}),
        ({"da-doc": "chua"}, {"old", "today", "read"}),
        ({"da-doc": "tat-ca"}, {"old", "today", "read"}),
        ({"ngay-dang": "today"}, {"today", "read"}),
        ({"ngay-dang": "today", "da-doc": "tat-ca"}, {"today", "read"}),
    ],
)
def test_the_button_follows_each_filter(
    owner: Client, query: dict[str, str], expected: set[str]
) -> None:
    fetch(source(), news("old"), news("today"), news("read"))
    Item.objects.filter(key="old").update(sort_at=T0 - timedelta(days=3))
    mark("read")
    page = press(owner, owner.get(ITEMS, query))
    assert page.redirect_chain == [(f"{ITEMS}?{urlencode(sorted(query.items()))}".rstrip("?"), 302)]
    assert read_keys() == expected
    assert f"Đã đánh dấu {len(expected) - 1} bài là đã đọc." in page.content.decode()


def test_there_is_no_button_when_the_list_has_no_unread_article(owner: Client) -> None:
    fetch(source(), news("one"), news("two"))
    mark("one")
    assert MARK_ALL in owner.get(ITEMS).content.decode()
    assert MARK_ALL in owner.get(ITEMS, {"da-doc": "tat-ca"}).content.decode()
    assert MARK_ALL not in owner.get(ITEMS, {"da-doc": "roi"}).content.decode()
    assert MARK_ALL not in owner.get(ITEMS, {"da-doc": "khac"}).content.decode()


@pytest.mark.parametrize("meanwhile", ["the search ended", "another tab searched"])
def test_the_button_keeps_to_the_search_of_its_page(owner: Client, meanwhile: str) -> None:
    fetch(source(), news("one", "Bão một"), news("two", "Bão hai"), news("three", "Nắng"))
    mark("one")
    page = search(owner, "bão")
    if meanwhile == "the search ended":
        cache.clear()
    else:
        search(owner, "nắng")
    back = press(owner, page)
    assert "Đã đánh dấu 1 bài là đã đọc." in back.content.decode()
    assert read_keys() == {"one", "two"}
    # The list that opens is the searched one again.
    assert back.context["feed_search"] == "bão"
    assert (keys(back), chosen(back)) == ({"one", "two"}, ["Tất cả"])


def test_a_page_without_a_search_ignores_the_one_of_another_tab(owner: Client) -> None:
    fetch(source(), news("one", "Bão một"), news("two"))
    page = owner.get(ITEMS)
    search(owner, "bão")
    back = press(owner, page)
    assert read_keys() == {"one", "two"}
    assert back.context["feed_search"] == ""


def test_a_search_made_with_the_pin_does_not_come_back_after_the_lock(owner: Client) -> None:
    fetch(source(), news("one", "Bão CANARY-PRIVATE"))
    unlock(owner)
    page = search(owner, "bão canary-private")
    assert keys(page) == {"one"}
    lock_in_another_tab(owner)
    address, fields = mark_all_form(page)
    assert_pin_page(owner.post(address, fields), back_to=ITEMS)
    assert read_keys() == set()
    assert owner.get(ITEMS).context["feed_search"] == ""


def test_the_button_never_repeats_a_term_in_an_address(owner: Client) -> None:
    fetch(source(), news("one"))
    address, fields = mark_all_form(owner.get(ITEMS))
    for query, expected in (("q=Tin", ITEMS), ("q=Tin&da-doc=chua", f"{ITEMS}?da-doc=chua")):
        assert owner.post(f"{address}{query}", fields)["Location"] == expected


def test_a_hidden_source_is_in_no_count_and_no_marking(owner: Client) -> None:
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE")
    fetch(hidden, news("hidden", "Tin CANARY-PRIVATE"))  # its id is below the newest one shown
    force_nsfw(hidden)
    shown = source()
    fetch(shown, news("one"))
    hidden_id = pk("hidden")
    assert [row.key for row in selectors.list_items(mode=PUBLIC, read=False)] == ["one"]
    counts = {row.pk: row.unread_count for row in selectors.list_sources(mode=PUBLIC)}
    assert counts == {shown.pk: 1}
    sources = owner.get("/admin/feed/source/").content.decode()
    assert sources.count("chưa đọc /") == 1

    answers = [
        owner.post(
            reverse("api:mark_items"), {"item_ids": [str(item_id)], "read": True},
            content_type="application/json",
        )
        for item_id in (hidden_id, uuid4())
    ]  # fmt: skip
    assert [answer.status_code for answer in answers] == [404, 404]
    assert answers[0].json() == answers[1].json()

    back = press(owner, owner.get(ITEMS))
    assert "Đã đánh dấu 1 bài là đã đọc." in back.content.decode()
    assert Item.objects.get(pk=hidden_id).read_at is None
    assert read_keys() == {"one"}


def test_an_article_that_came_after_the_page_stays_unread(owner: Client) -> None:
    """Its `first_seen_at` is before the page: the site answered slowly."""
    feed = source()
    fetch(feed, news("one"))
    page = owner.get(ITEMS)
    answer = FakeFetcher({feed.url: FetchAnswer(200, rss(news("one"), news("late")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0 - timedelta(minutes=5), fetcher=answer)
    assert "Đã đánh dấu 1 bài là đã đọc." in press(owner, page).content.decode()
    assert read_keys() == {"one"}
    again = owner.post(*mark_all_form(page), follow=True)
    assert NOTHING_TO_MARK in again.content.decode()
    assert read_keys() == {"one"}


def test_the_button_refuses_a_get_a_stranger_and_a_broken_form(owner: Client) -> None:
    fetch(source(), news("one"))
    address, fields = mark_all_form(owner.get(ITEMS))
    assert owner.get(address).status_code == 405
    for newest in ({}, {"newest": "khong-phai-id"}):
        assert owner.post(address, {"page_search": "", **newest}).status_code == 400
    # A filter the list cannot read: the list page answers for it, and nothing is marked.
    wrong = owner.post(f"{address}id=khong-phai-id", fields)
    assert (wrong.status_code, wrong["Location"]) == (302, f"{ITEMS}?id=khong-phai-id")
    strict = Client(enforce_csrf_checks=True)
    strict.cookies.update(owner.cookies)
    del fields["csrfmiddlewaretoken"]
    assert strict.post(address, fields).status_code == 403
    get_user_model().objects.update(is_superuser=False)
    assert owner.post(address, fields).status_code == 403
    assert read_keys() == set()
    account = get_user_model().objects.get()
    account.user_permissions.add(
        Permission.objects.get(codename="view_item", content_type__app_label="feed")
    )
    assert owner.post(address, fields).status_code == 302
    assert read_keys() == {"one"}


# --- opening a headline ------------------------------------------------------------------


def test_the_script_marks_a_headline_without_holding_it_back(owner: Client) -> None:
    fetch(source(), news("one"))
    html = owner.get(ITEMS).content.decode()
    assert re.search(r'<script src="[^"]*feed/read\.js"></script>', html)
    path = finders.find("feed/read.js")
    assert isinstance(path, str)
    script = Path(path).read_text(encoding="utf-8")
    # What the script looks for is on the page.
    row = html[html.index('id="result_list"') :]
    assert re.search(r'<td class="field-article_title"><a href="https://example\.test/one"', row)
    assert f'name="_selected_action" value="{pk("one")}"' in row
    assert '<td class="field-read_mark"></td>' in row
    assert 'name="csrfmiddlewaretoken"' in html
    for hook in (
        "#result_list .field-article_title a", 'input[name="_selected_action"]',
        ".field-read_mark", 'input[name="csrfmiddlewaretoken"]', "X-CSRFToken", "keepalive: true",
        reverse("api:mark_items"),
    ):  # fmt: skip
        assert hook in script, hook
    assert "preventDefault" not in script
    assert "stopPropagation" not in script


def test_opening_a_headline_leaves_it_out_of_the_next_list(owner: Client) -> None:
    fetch(source(), news("one"), news("two"))
    body = {"item_ids": [str(pk("one"))], "read": True}  # what the script sends
    sent = owner.post(reverse("api:mark_items"), body, content_type="application/json")
    assert sent.status_code == 200
    assert keys(owner.get(ITEMS)) == {"two"}
