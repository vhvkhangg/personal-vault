"""Ngày đăng stays within the years 1900 to 2100, in the form, the API and a feed."""

from datetime import UTC, datetime
from typing import Any

import pytest
from django.test import Client

from apps.feed import selectors, services
from apps.feed.adapters import FetchAnswer
from apps.feed.models import Article, Item
from apps.feed.parsing import parse_feed
from apps.feed.tests.factories import ARTICLE_URL, T0, FakeFetcher, article, rss, rss_item, source
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client

JSON = "application/json"
ARTICLES = "/api/feed/articles"
ADD = "/admin/feed/article/add/"
MESSAGE = "Ngày đăng phải từ năm 1900 đến năm 2100."
PUBLIC = PrivacyMode.PUBLIC
OUTSIDE = (
    "0001-01-01", "1899-12-31T23:59", "2101-01-01", "9999-12-31T23:59-07:00", "9999-12-31T23:59",
    "0001-01-01T00:00+07:00",
)  # fmt: skip
INSIDE = ("1900-01-01", "2100-12-31T23:59")
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


@pytest.mark.parametrize("text", OUTSIDE)
def test_api_refuses_a_year_outside_the_range(owner: Client, text: str) -> None:
    body = {"names": [{"text": "Bài thử", "language": "vi"}], "url": ARTICLE_URL}
    refused = owner.post(ARTICLES, {**body, "published_at": text}, content_type=JSON)
    assert (refused.status_code, refused.json()) == (400, {"detail": MESSAGE})
    assert not Article.objects.exists()
    saved = article()
    changed = owner.patch(f"{ARTICLES}/{saved.pk}", {"published_at": text}, content_type=JSON)
    assert (changed.status_code, changed.json()) == (400, {"detail": MESSAGE})
    assert selectors.get_article(saved.pk, mode=PUBLIC).published_at is None


@pytest.mark.parametrize("text", INSIDE)
def test_api_takes_the_first_and_last_day_of_the_range(owner: Client, text: str) -> None:
    saved = article()
    changed = owner.patch(f"{ARTICLES}/{saved.pk}", {"published_at": text}, content_type=JSON)
    assert changed.status_code == 200
    assert changed.json()["published_at"] is not None
    assert owner.get("/admin/feed/article/").status_code == 200


def form(day: str, time: str = "00:00") -> dict[str, Any]:
    return {
        "name": "Bài thử", "url": ARTICLE_URL, "published_at_0": day, "published_at_1": time,
    }  # fmt: skip


@pytest.mark.parametrize("year", ["0001", "1899", "2101", "9999"])
def test_form_refuses_a_year_outside_the_range(owner: Client, year: str) -> None:
    for time in ("00:00", "23:59"):
        for day in (f"{year}-01-01", f"{year}-12-31"):
            page = owner.post(ADD, form(day, time))
            assert page.status_code == 200
            assert page.context["adminform"].form.errors == {"published_at": [MESSAGE]}
    assert not Article.objects.exists()


@pytest.mark.parametrize(("day", "time"), [("1900-01-01", "00:00"), ("2100-12-31", "23:59")])
def test_form_takes_the_first_and_last_day_of_the_range(owner: Client, day: str, time: str) -> None:
    assert owner.post(ADD, form(day, time)).status_code == 302
    saved = Article.objects.get()
    assert saved.published_at is not None
    change = f"/admin/feed/article/{saved.pk}/change/"
    again = owner.post(change, {**form(day, time), **change_token(owner, change)})
    assert again.status_code == 302


def dated(key: str, day: str) -> str:
    return rss_item(key).replace("</item>", f"<pubDate>{day}</pubDate></item>")


@pytest.mark.parametrize(
    ("year", "kept"),
    [("0001", False), ("1899", False), ("1900", True), ("2100", True), ("2101", False),
     ("9999", False)],
)  # fmt: skip
def test_a_feed_date_outside_the_range_is_no_date(owner: Client, year: str, kept: bool) -> None:
    feed = source()
    body = rss(dated("one", f"{year}-06-15T00:00:00Z"))
    answer = FakeFetcher({feed.url: FetchAnswer(200, body)})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=answer)
    row = Item.objects.get()
    expected = datetime(int(year), 6, 15, tzinfo=UTC) if kept else None
    assert (row.published_at, row.sort_at) == (expected, expected or T0)
    assert owner.get("/admin/feed/item/").status_code == 200


def test_an_impossible_published_date_falls_back_to_the_updated_one() -> None:
    body = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>one</id><title>Tin</title>
    <published>0001-01-01T00:00:00Z</published><updated>2026-12-14T00:00:00Z</updated>
    </entry></feed>"""
    parsed = parse_feed(body, now=T0)
    assert parsed is not None
    assert parsed.items[0].published_at == datetime(2026, 12, 14, tzinfo=UTC)


def test_an_article_fetched_before_the_rule_is_saved_without_its_impossible_date() -> None:
    feed = source()
    answer = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=answer)
    Item.objects.update(published_at=datetime(1, 1, 1, tzinfo=UTC))
    (saved,) = services.save_items([Item.objects.get().pk], mode=PUBLIC, now=T0).saved
    assert selectors.get_article(saved, mode=PUBLIC).published_at is None
