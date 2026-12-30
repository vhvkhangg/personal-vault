"""Read marks of Bài mới: services, selectors and API (docs/modules/small-gaps.md → 5. Feeds)."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.feed import selectors, services
from apps.feed.adapters import FetchAnswer, FetchFailed
from apps.feed.models import FetchOutcome, Item, Source
from apps.feed.tests.factories import FEED_URL, T0, FakeFetcher, article, rss, rss_item, source
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

JSON = "application/json"
ITEMS = "/api/feed/items"
READ = f"{ITEMS}/read"
PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
LATER = T0 + timedelta(hours=1)
pytestmark = pytest.mark.django_db


def fetched(feed: Source, *keys: str) -> dict[str, UUID]:
    body = rss(*(rss_item(key, url=f"https://example.test/{key}") for key in keys))
    answer = FakeFetcher({feed.url: FetchAnswer(200, body)})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=answer)
    return dict(Item.objects.filter(source=feed).values_list("key", "pk"))


def mark(*ids: UUID, read: bool = True) -> int:
    return services.mark_items(ids, mode=PUBLIC, read=read, now=T0)


def read_keys() -> set[str]:
    return set(selectors.list_items(mode=PUBLIC, read=True).values_list("key", flat=True))


def test_marks_go_both_ways_and_a_second_time_changes_nothing() -> None:
    ids = fetched(source(), "one", "two", "three")
    before = SyncChange.objects.count()
    assert mark(ids["one"], ids["two"], ids["one"]) == 2
    assert read_keys() == {"one", "two"}
    assert services.mark_items([ids["one"]], mode=PUBLIC, read=True, now=LATER) == 0
    assert Item.objects.get(pk=ids["one"]).read_at == T0  # the first reading counts
    assert mark(ids["one"], ids["three"], read=False) == 1
    assert read_keys() == {"two"}
    assert mark(ids["one"], read=False) == 0
    assert mark() == 0
    assert SyncChange.objects.count() == before


def test_an_article_not_seen_or_gone_stops_the_whole_marking() -> None:
    ids = fetched(source(), "one")
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    answer = FakeFetcher({hidden.url: FetchAnswer(200, rss(rss_item("hidden")))})
    services.fetch_sources([hidden.pk], mode=PRIVATE, now=T0, fetcher=answer)
    trashed = source(url=f"{FEED_URL}/trash", name="Nguồn bỏ")
    in_trash = fetched(trashed, "trashed")["trashed"]
    vault.trash_entry(trashed.pk, mode=PUBLIC, now=T0)
    for other in (uuid4(), Item.objects.get(source=hidden).pk, in_trash):
        with pytest.raises(services.ItemNotFound):
            mark(ids["one"], other)
    assert not Item.objects.filter(read_at__isnull=False).exists()


def test_one_marking_takes_at_most_a_thousand_articles() -> None:
    one = fetched(source(), "one")["one"]
    with pytest.raises(services.TooManyItems):
        mark(one, *(uuid4() for _ in range(1000)))
    with pytest.raises(services.ItemNotFound):  # a thousand is within the limit
        mark(one, *(uuid4() for _ in range(999)))
    assert not read_keys()


def test_a_corrected_headline_a_fetch_and_a_304_keep_the_mark() -> None:
    feed = source()
    mark(fetched(feed, "one", "two")["one"])
    corrected = rss(rss_item("one", title="Tiêu đề đã sửa"), rss_item("two"), rss_item("new"))
    replies: tuple[FetchAnswer | FetchFailed, ...] = (
        FetchAnswer(200, corrected), FetchAnswer(304), FetchFailed(FetchOutcome.NETWORK),
    )  # fmt: skip
    for step, reply in enumerate(replies, start=1):
        services.fetch_sources(
            [feed.pk], mode=PUBLIC, now=T0 + timedelta(hours=step),
            fetcher=FakeFetcher({feed.url: reply}),
        )  # fmt: skip
        assert read_keys() == {"one"}
    row = Item.objects.get(key="one")
    assert (row.title, row.read_at) == ("Tiêu đề đã sửa", T0)


def test_a_source_with_a_new_address_starts_with_unread_articles() -> None:
    feed = source()
    mark(fetched(feed, "one")["one"])
    feed = services.update_source(
        feed.pk, mode=PUBLIC, now=T0, changes={"url": "https://moved.test/rss"}
    )
    assert not read_keys()
    fetched(feed, "one")
    row = selectors.list_items(mode=PUBLIC).get()
    assert (row.key, row.read_at) == ("one", None)


def test_saving_an_article_does_not_mark_it() -> None:
    ids = fetched(source(), "one")
    assert services.save_items([ids["one"]], mode=PUBLIC, now=T0).saved
    assert not read_keys()


def test_mark_all_takes_the_unread_ones_of_the_list_up_to_the_newest_shown() -> None:
    feed, other = source(), source(url=f"{FEED_URL}/other", name="Nguồn khác")
    ids = fetched(feed, "one", "two")
    fetched(other, "other")
    mark(ids["one"])
    newest = max(Item.objects.values_list("pk", flat=True))
    late = fetched(feed, "one", "two", "late")["late"]
    items = selectors.list_items(mode=PUBLIC, source_id=feed.pk)
    assert services.mark_all_read(items, newest=newest, now=LATER) == 1
    assert Item.objects.get(pk=ids["one"]).read_at == T0
    assert Item.objects.get(pk=ids["two"]).read_at == LATER
    assert read_keys() == {"one", "two"}
    assert services.mark_all_read(items, newest=newest, now=LATER) == 0
    assert services.mark_all_read(items, newest=late, now=LATER) == 1


def test_sources_count_their_unread_articles_beside_all_of_them() -> None:
    feed, empty = source(), source(url=f"{FEED_URL}/empty", name="Nguồn trống")
    ids = fetched(feed, "one", "two", "three")
    mark(ids["one"])
    rows = {row.pk: row for row in selectors.list_sources(mode=PUBLIC)}
    assert (rows[feed.pk].unread_count, rows[feed.pk].item_count) == (2, 3)
    assert (rows[empty.pk].unread_count, rows[empty.pk].item_count) == (0, 0)
    services.update_source(feed.pk, mode=PUBLIC, now=T0, changes={"url": f"{FEED_URL}/moved"})
    moved = selectors.get_source(feed.pk, mode=PUBLIC)
    assert (moved.unread_count, moved.item_count) == (0, 0)


def test_the_source_page_asks_as_many_questions_for_thirty_sources_as_for_two() -> None:
    owner = make_owner_client()
    counts = []
    for size in (2, 28):
        for index in range(size):
            feed = source(url=f"{FEED_URL}/{size}/{index}", name=f"Nguồn {size} {index}")
            fetched(feed, "one", "two")
        owner.get("/admin/feed/source/")  # what is read once and kept
        with CaptureQueriesContext(connection) as queries:
            page = owner.get("/admin/feed/source/")
        counts.append(len(queries))
    assert page.content.decode().count("2 chưa đọc / 2") == 30
    assert counts[0] == counts[1]


# --- API ---------------------------------------------------------------------------------


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def test_api_marks_and_lists_by_the_mark(owner: Client) -> None:
    ids = fetched(source(), "one", "two")
    body = {"item_ids": [str(ids["one"])], "read": True}
    for changed in (1, 0):
        answer = owner.post(READ, body, content_type=JSON)
        assert (answer.status_code, answer.json()) == (200, {"changed": changed})

    def listed(**query: str) -> dict[str, bool]:
        rows = owner.get(ITEMS, query).json()["items"]
        return {row["url"].rsplit("/", 1)[1]: row["read"] for row in rows}

    assert listed() == {"one": True, "two": False}
    assert listed(read="true") == {"one": True}
    assert listed(read="false") == {"two": False}
    undone = owner.post(READ, {**body, "read": False}, content_type=JSON)
    assert undone.json() == {"changed": 1}
    assert listed(read="true") == {}


def test_api_refuses_an_unknown_article_too_many_and_a_missing_choice(owner: Client) -> None:
    one = str(fetched(source(), "one")["one"])
    missing = owner.post(READ, {"item_ids": [one, str(uuid4())], "read": True}, content_type=JSON)
    assert (missing.status_code, missing.json()) == (404, {"detail": "Không tìm thấy."})
    for body in (
        {"item_ids": [str(new_id()) for _ in range(1001)], "read": True},
        {"item_ids": [one]},
        {"read": True},
        {"item_ids": [one], "read": True, "extra": 1},
    ):
        assert owner.post(READ, body, content_type=JSON).status_code == 422
    assert owner.get(READ).status_code == 405
    assert not read_keys()


def test_api_marking_needs_the_login_and_the_csrf_token(owner: Client) -> None:
    body = {"item_ids": [str(fetched(source(), "one")["one"])], "read": True}
    assert Client().post(READ, body, content_type=JSON).status_code == 401
    strict = Client(enforce_csrf_checks=True)
    strict.cookies.update(owner.cookies)
    assert strict.post(READ, body, content_type=JSON).status_code == 403
    assert not read_keys()


# --- migration ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_the_read_mark_migrates_back_and_forward_without_touching_the_articles() -> None:
    ids = fetched(source(), "one", "two")
    article()
    mark(ids["one"])

    def columns() -> set[str]:
        with connection.cursor() as cursor:
            table = connection.introspection.get_table_description(cursor, "feed_item")
        return {column.name for column in table}

    try:
        call_command("migrate", "feed", "0002_article_url_help", verbosity=0)
        assert "read_at" not in columns()
    finally:
        call_command("migrate", "feed", verbosity=0)
    assert "read_at" in columns()
    assert dict(Item.objects.values_list("key", "pk")) == ids
    assert not Item.objects.filter(read_at__isnull=False).exists()
