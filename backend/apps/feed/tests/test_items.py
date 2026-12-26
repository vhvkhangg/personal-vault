from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.feed import selectors, services
from apps.feed.adapters import FetchAnswer
from apps.feed.models import FetchState, Item
from apps.feed.tests.factories import (
    ARTICLE_URL,
    FEED_URL,
    T0,
    FakeFetcher,
    article,
    rss,
    rss_item,
    source,
)
from apps.vault import services as vault
from apps.vault.models import SyncChange
from apps.vault.selectors import PRIMARY_NAME
from shared.privacy import PrivacyMode

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
pytestmark = pytest.mark.django_db


def test_save_copies_article_fields_and_reports_repeats_and_missing_links() -> None:
    feed = source()
    body = rss(
        "<item><title>Bài để lưu</title><description>Một tóm tắt</description>"
        f"<link>{ARTICLE_URL}</link><pubDate>Tue, 15 Dec 2026 09:12:00 +0700</pubDate></item>",
        rss_item("no-link", url=""),
    )
    services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=T0, fetcher=FakeFetcher({feed.url: FetchAnswer(200, body)})
    )
    linked = Item.objects.get(source=feed, url=ARTICLE_URL)
    no_link = Item.objects.get(source=feed, url="")
    first = services.save_items([linked.pk, no_link.pk], mode=PUBLIC, now=T0)
    assert first.message() == "Đã lưu 1 bài. 1 bài không có link nên không lưu được."
    (saved_id,) = first.saved
    saved = selectors.get_article(saved_id, mode=PUBLIC)
    assert getattr(saved, PRIMARY_NAME) == linked.title
    assert (saved.url, saved.site, saved.summary, saved.published_at) == (
        linked.url,
        "example.test",
        linked.summary,
        linked.published_at,
    )
    assert saved.nsfw is False
    assert selectors.list_items(mode=PUBLIC).get(pk=linked.pk).saved
    second = services.save_items([linked.pk], mode=PUBLIC, now=T0)
    assert second.message() == "Chưa lưu bài nào. 1 bài đã lưu từ trước, bỏ qua."
    assert services.save_items([], mode=PUBLIC, now=T0).message() == "Chưa lưu bài nào."


def test_same_link_in_one_batch_is_saved_once() -> None:
    feed = source()
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one"), rss_item("two")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    result = services.save_items(
        list(Item.objects.values_list("pk", flat=True)), mode=PUBLIC, now=T0
    )
    assert len(result.saved) == result.already_saved == 1
    assert result.message() == "Đã lưu 1 bài. 1 bài đã lưu từ trước, bỏ qua."


def test_saving_a_title_without_letters_or_digits_uses_the_available_summary() -> None:
    feed = source()
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one", title="!!!")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    item = Item.objects.get(source=feed)
    assert item.title == "!!!"
    (saved_id,) = services.save_items([item.pk], mode=PUBLIC, now=T0).saved
    assert getattr(selectors.get_article(saved_id, mode=PUBLIC), PRIMARY_NAME) == "Tóm tắt thử"


def test_visibility_of_saved_flag_and_save_dedup_ignore_hidden_and_trashed_articles() -> None:
    feed = source()
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    item_id = Item.objects.get(source=feed).pk
    hidden = article(name="Bài CANARY-PRIVATE", nsfw=True)
    assert selectors.list_items(mode=PRIVATE).get(pk=item_id).saved
    assert not selectors.list_items(mode=PUBLIC).get(pk=item_id).saved
    (copy,) = services.save_items([item_id], mode=PUBLIC, now=T0).saved
    assert copy != hidden.pk
    assert selectors.list_items(mode=PUBLIC).get(pk=item_id).saved
    vault.trash_entry(copy, mode=PUBLIC, now=T0)
    assert not selectors.list_items(mode=PUBLIC).get(pk=item_id).saved
    assert services.save_items([item_id], mode=PUBLIC, now=T0).saved


def test_save_copies_no_mark_and_the_public_batch_is_atomic() -> None:
    public = source()
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    fetcher = FakeFetcher({
        public.url: FetchAnswer(200, rss(rss_item("public"))),
        hidden.url: FetchAnswer(200, rss(rss_item(
            "private", title="Bài CANARY-PRIVATE", url=f"{ARTICLE_URL}/CANARY-PRIVATE",
        ))),
    })  # fmt: skip
    services.fetch_sources([], mode=PRIVATE, now=T0, fetcher=fetcher)
    public_item, private_item = (Item.objects.get(source=feed).pk for feed in (public, hidden))
    before = SyncChange.objects.count()
    for invalid in (private_item, uuid4()):
        with pytest.raises(services.ItemNotFound):
            services.save_items([public_item, invalid], mode=PUBLIC, now=T0)
    assert not selectors.list_articles(mode=PRIVATE).exists()
    assert SyncChange.objects.count() == before
    (saved_id,) = services.save_items([private_item], mode=PRIVATE, now=T0).saved
    saved = selectors.get_article(saved_id, mode=PRIVATE)
    assert saved.nsfw is False
    assert selectors.list_articles(mode=PUBLIC).get().pk == saved_id


def test_source_trash_restore_purge_controls_items_and_state_but_not_saved_copy() -> None:
    feed = source()
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one")))})
    services.fetch_sources([feed.pk], mode=PRIVATE, now=T0, fetcher=fetcher)
    item_id = Item.objects.get(source=feed).pk
    (copy,) = services.save_items([item_id], mode=PRIVATE, now=T0).saved
    vault.trash_entry(feed.pk, mode=PRIVATE, now=T0)
    assert not selectors.list_items(mode=PRIVATE).exists()
    assert not services.fetch_sources([], mode=PRIVATE, now=T0, fetcher=FakeFetcher()).results
    vault.restore_entry(feed.pk, mode=PRIVATE, now=T0)
    assert selectors.list_items(mode=PRIVATE).get().pk == item_id
    vault.trash_entry(feed.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(feed.pk, mode=PRIVATE)
    assert not Item.objects.filter(pk=item_id).exists()
    assert not FetchState.objects.filter(pk=feed.pk).exists()
    assert selectors.get_article(copy, mode=PRIVATE).pk == copy


def test_item_search_across_title_and_summary_cannot_return_private_rows_in_public() -> None:
    public = source()
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    fetcher = FakeFetcher({
        public.url: FetchAnswer(200, rss(rss_item("public", title="Đà Nẵng", summary="Đón khách"))),
        hidden.url: FetchAnswer(200, rss(rss_item(
            "hidden", title="Đà Nẵng", summary="Đón khách CANARY-PRIVATE",
        ))),
    })  # fmt: skip
    services.fetch_sources([], mode=PRIVATE, now=T0, fetcher=fetcher)
    article(name="Bài CANARY-PRIVATE", nsfw=True)
    items = selectors.list_items(mode=PRIVATE)

    public_result = selectors.search_items(items, "nẵng đón", mode=PUBLIC)
    private_result = selectors.search_items(items, "nẵng đón", mode=PRIVATE)

    assert set(public_result.values_list("key", flat=True)) == {"public"}
    assert set(private_result.values_list("key", flat=True)) == {"public", "hidden"}
    assert not public_result.get().saved
    assert private_result.get(key="public").saved
    visible = selectors.search_items(items, "", mode=PUBLIC)
    row = visible.get()
    assert row.key == "public"
    assert not row.saved


@settings(max_examples=12, deadline=None)
@given(hidden=st.booleans(), trashed=st.booleans())
def test_items_are_visible_in_public_exactly_for_live_sources_without_the_mark(
    hidden: bool, trashed: bool
) -> None:
    from django.db import transaction

    with transaction.atomic():
        marker = "CANARY-PRIVATE" if hidden else "public"
        feed = source(url=f"{FEED_URL}/{marker}", name=f"Nguồn {marker}", nsfw=hidden)
        body = rss(rss_item(
            "one", title=f"Bài {marker}", summary=f"Tóm tắt {marker}",
            url=f"{ARTICLE_URL}/{marker}",
        ))  # fmt: skip
        fake = FakeFetcher({feed.url: FetchAnswer(200, body)})
        services.fetch_sources([feed.pk], mode=PRIVATE, now=T0, fetcher=fake)
        if trashed:
            vault.trash_entry(feed.pk, mode=PRIVATE, now=T0)
        expected = [] if hidden or trashed else [feed.pk]
        assert (
            list(selectors.list_items(mode=PUBLIC).values_list("source_id", flat=True)) == expected
        )
        transaction.set_rollback(True)


def test_changing_address_hides_old_items_until_restored_and_keeps_other_sources() -> None:
    old_url = "https://old.test/rss"
    new_url = "https://new.test/rss"
    moved = source(url=old_url, name="Nguồn đổi")
    other = source(url="https://other.test/rss", name="Nguồn khác")
    fetcher = FakeFetcher(
        {
            old_url: FetchAnswer(200, rss(rss_item("old", title="Bài trang cũ"))),
            other.url: FetchAnswer(200, rss(rss_item("stay", title="Bài nguồn khác"))),
        }
    )
    services.fetch_sources([moved.pk, other.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    old_item = Item.objects.get(source=moved, key="old")
    (saved_id,) = services.save_items([old_item.pk], mode=PUBLIC, now=T0).saved

    # Change address with NO fetch.
    services.update_source(moved.pk, mode=PUBLIC, now=T0, changes={"url": new_url})

    assert list(selectors.list_items(mode=PUBLIC).values_list("key", flat=True)) == ["stay"]
    assert list(selectors.list_items(mode=PRIVATE).values_list("key", flat=True)) == ["stay"]
    assert (
        list(
            selectors.search_items(Item.objects.all(), "trang cũ", mode=PUBLIC).values_list(
                "key", flat=True
            )
        )
        == []
    )
    assert (
        list(
            selectors.search_items(Item.objects.all(), "trang cũ", mode=PRIVATE).values_list(
                "key", flat=True
            )
        )
        == []
    )
    assert selectors.get_source(moved.pk, mode=PUBLIC).item_count == 0
    assert selectors.get_source(other.pk, mode=PUBLIC).item_count == 1
    with pytest.raises(services.ItemNotFound):
        services.save_items([old_item.pk], mode=PUBLIC, now=T0)
    assert selectors.get_article(saved_id, mode=PUBLIC).pk == saved_id

    # Put the old address back before any fetch -> items show again everywhere.
    services.update_source(moved.pk, mode=PUBLIC, now=T0, changes={"url": old_url})
    assert set(selectors.list_items(mode=PUBLIC).values_list("key", flat=True)) == {"old", "stay"}
    assert list(
        selectors.search_items(Item.objects.all(), "trang cũ", mode=PUBLIC).values_list(
            "key", flat=True
        )
    ) == ["old"]
    assert selectors.get_source(moved.pk, mode=PUBLIC).item_count == 1
    assert services.save_items([old_item.pk], mode=PUBLIC, now=T0).already_saved == 1


def test_item_with_tracking_tail_is_recognized_as_saved_across_sources_and_manual_entry() -> None:
    first_source = source(url=f"{FEED_URL}/one", name="Nguồn một")
    second_source = source(url=f"{FEED_URL}/two", name="Nguồn hai")
    short_url = "https://example.test/bao-so-9.html"
    manual_url = "https://vnexpress.net/bao-so-9-1234567.html"
    fetcher = FakeFetcher(
        {
            first_source.url: FetchAnswer(
                200, rss(rss_item("a", url=f"{short_url}?utm_source=zalo"))
            ),
            second_source.url: FetchAnswer(
                200,
                rss(
                    rss_item("b", url=f"{short_url}?utm_source=rss"),
                    rss_item("c", url=f"{manual_url}?utm_source=rss"),
                ),
            ),
        }
    )
    services.fetch_sources([first_source.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    first_item = Item.objects.get(source=first_source, key="a")
    assert len(services.save_items([first_item.pk], mode=PUBLIC, now=T0).saved) == 1
    article(url=f"{manual_url}#vn_source=Home&vn_medium=Item-1")

    services.fetch_sources([second_source.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    items = {
        item.key: item for item in selectors.list_items(mode=PUBLIC, source_id=second_source.pk)
    }
    assert items["b"].saved is True
    assert items["c"].saved is True
    for key in ("b", "c"):
        result = services.save_items([items[key].pk], mode=PUBLIC, now=T0)
        assert result.message() == "Chưa lưu bài nào. 1 bài đã lưu từ trước, bỏ qua."


def test_batch_items_differing_only_in_tracking_tail_are_saved_once() -> None:
    feed = source()
    body = rss(
        rss_item("one", url=f"{ARTICLE_URL}?utm_source=rss"),
        rss_item("two", url=f"{ARTICLE_URL}#vn_source=Home&vn_medium=Item-1"),
    )
    services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=T0, fetcher=FakeFetcher({feed.url: FetchAnswer(200, body)})
    )
    result = services.save_items(
        list(Item.objects.filter(source=feed).values_list("pk", flat=True)),
        mode=PUBLIC,
        now=T0,
    )
    assert len(result.saved) == result.already_saved == 1
    assert result.message() == "Đã lưu 1 bài. 1 bài đã lưu từ trước, bỏ qua."
    assert selectors.get_article(result.saved[0], mode=PUBLIC).url == ARTICLE_URL


def test_saved_item_ids_agrees_with_list_items_saved_mark() -> None:
    feed = source()
    body = rss(
        rss_item("saved", url="https://example.test/saved"),
        rss_item("unsaved", url="https://example.test/unsaved"),
        rss_item("no-link", url=""),
        rss_item("trashed", url="https://example.test/trashed"),
    )
    services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=T0, fetcher=FakeFetcher({feed.url: FetchAnswer(200, body)})
    )
    by_key = {item.key: item for item in Item.objects.filter(source=feed)}
    services.save_items([by_key["saved"].pk, by_key["trashed"].pk], mode=PUBLIC, now=T0)
    trashed_article = selectors.list_articles(mode=PUBLIC).get(url="https://example.test/trashed")
    vault.trash_entry(trashed_article.pk, mode=PUBLIC, now=T0)

    listed = list(selectors.list_items(mode=PUBLIC, source_id=feed.pk))
    expected = {item.pk for item in listed if item.saved}
    assert expected == {by_key["saved"].pk}
    assert selectors.saved_item_ids([item.pk for item in listed], mode=PUBLIC) == expected
