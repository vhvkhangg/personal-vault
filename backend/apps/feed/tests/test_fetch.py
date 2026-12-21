import logging
from datetime import timedelta
from threading import get_ident
from uuid import uuid4

import pytest
from django.db import transaction

from apps.feed import selectors, services
from apps.feed.adapters import FetchAnswer, FetchFailed
from apps.feed.models import FetchOutcome, FetchState, Item
from apps.feed.tests.factories import FEED_URL, T0, FakeFetcher, rss, rss_item, source
from apps.vault import services as vault
from apps.vault.models import SyncChange
from apps.vault.selectors import EntryNotFound
from shared.privacy import PrivacyMode

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
FORM_HELP = (
    "Địa chỉ của RSS/Atom, không phải trang chủ. Ví dụ: "
    "https://vnexpress.net/rss/tin-moi-nhat.rss. Trên trang web, tìm biểu tượng RSS "
    "hoặc link có chữ rss, feed, atom."
)

pytestmark = pytest.mark.django_db


def test_first_fetch_adds_articles_and_uses_worker_only_for_network() -> None:
    feed = source()
    before = SyncChange.objects.count()
    request_thread = get_ident()

    class ThreadFetcher:
        def fetch(self, url: str, *, etag: str, last_modified: str) -> FetchAnswer:
            assert get_ident() != request_thread
            assert (url, etag, last_modified) == (feed.url, "", "")
            return FetchAnswer(200, rss(rss_item("one"), rss_item("two")), '"v1"', "last-modified")

    run = services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=ThreadFetcher())
    (result,) = run.results
    assert (result.source_id, result.outcome, result.new_count) == (feed.pk, FetchOutcome.NEW, 2)
    assert result.message() == "2 bài mới"
    assert run.summary_text() == "Đã lấy 1 nguồn: 2 bài mới."
    items = selectors.list_items(mode=PUBLIC)
    assert all(item.pk.version == 7 and str(item) == str(item.pk) for item in items)
    assert items.count() == 2
    assert SyncChange.objects.count() == before
    assert selectors.get_source(feed.pk, mode=PUBLIC).item_count == 2
    assert str(FetchState.objects.get(pk=feed.pk)) == str(feed.pk)


def test_second_fetch_keeps_old_fields_updates_seen_time_and_adds_only_new_keys() -> None:
    feed = source()
    responses = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one"), rss_item("two")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=responses)
    old = Item.objects.get(source=feed, key="one")
    later = T0 + timedelta(days=1)
    responses.answers[feed.url] = FetchAnswer(
        200, rss(rss_item("one", title="Bản sửa"), rss_item("three"), rss_item("three"))
    )
    run = services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=responses)
    assert run.summary_text() == "Đã lấy 1 nguồn: 1 bài mới."
    old.refresh_from_db()
    assert (old.title, old.first_seen_at, old.sort_at, old.last_seen_at) == (
        "Bài thử", T0, T0, later,
    )  # fmt: skip
    assert Item.objects.get(source=feed, key="two").last_seen_at == T0
    assert Item.objects.filter(source=feed).count() == 3


def test_oversized_undated_feed_keeps_the_same_500_items_across_fetches() -> None:
    feed = source()
    body = rss(*(rss_item(f"item-{index}") for index in range(600)))
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, body)})
    first = services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher).results[0]
    original_ids = set(Item.objects.filter(source=feed).values_list("pk", flat=True))

    later = T0 + timedelta(minutes=1)
    second = services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=fetcher).results[0]

    assert (first.new_count, second.outcome, second.new_count) == (
        500, FetchOutcome.NOTHING_NEW, 0,
    )  # fmt: skip
    items = Item.objects.filter(source=feed)
    assert set(items.values_list("pk", flat=True)) == original_ids
    assert set(items.values_list("key", flat=True)) == {f"item-{index}" for index in range(500)}


def test_reordered_archive_does_not_keep_readding_its_retained_tail() -> None:
    feed = source()
    posts = [rss_item(f"item-{index}") for index in range(600)]
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, rss(*reversed(posts)))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    fetcher.answers[feed.url] = FetchAnswer(200, rss(*posts))

    next_time = T0 + timedelta(minutes=1)
    services.fetch_sources([feed.pk], mode=PUBLIC, now=next_time, fetcher=fetcher)
    repeated = services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=next_time + timedelta(minutes=1), fetcher=fetcher
    ).results[0]

    assert (repeated.outcome, repeated.new_count) == (FetchOutcome.NOTHING_NEW, 0)
    items = Item.objects.filter(source=feed)
    assert set(items.values_list("key", flat=True)) == {f"item-{index}" for index in range(500)}


def test_fetch_does_not_count_an_incoming_article_pruned_against_cached_articles() -> None:
    feed = source()
    current = rss(*(rss_item(str(index)) for index in range(500)))
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, current)})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    old = (
        '<item><guid isPermaLink="false">old</guid><title>Bài quá cũ</title>'
        "<pubDate>Tue, 01 Dec 2020 08:00:00 GMT</pubDate></item>"
    )
    fetcher.answers[feed.url] = FetchAnswer(200, rss(old))

    run = services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)

    assert (run.results[0].outcome, run.results[0].new_count) == (FetchOutcome.NOTHING_NEW, 0)
    assert Item.objects.filter(source=feed).count() == 500
    assert not Item.objects.filter(source=feed, key="old").exists()


def test_fetch_still_records_new_articles_after_the_clock_moves_back() -> None:
    feed = source()
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one")))})
    later = T0 + timedelta(minutes=5)
    services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=fetcher)
    fetcher.answers[feed.url] = FetchAnswer(200, rss(rss_item("one"), rss_item("two")))

    run = services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)

    assert run.summary_text() == "Đã lấy 1 nguồn: 1 bài mới."
    assert FetchState.objects.get(pk=feed.pk).checked_at == T0
    assert set(Item.objects.filter(source=feed).values_list("key", flat=True)) == {"one", "two"}


def test_fetch_logs_a_private_failure_without_its_source_name_or_address(
    caplog: pytest.LogCaptureFixture,
) -> None:
    feed = source(
        name="Nguồn CANARY-PRIVATE", url=f"{FEED_URL}/CANARY-PRIVATE", nsfw=True,
    )  # fmt: skip
    fetcher = FakeFetcher({feed.url: FetchAnswer(403)})
    with caplog.at_level(logging.INFO, logger=services.__name__):
        services.fetch_sources([feed.pk], mode=PRIVATE, now=T0, fetcher=fetcher)

    assert f"source_id={feed.pk} outcome=refused" in caplog.text
    assert "CANARY-PRIVATE" not in caplog.text
    assert feed.url not in caplog.text


def test_304_is_nothing_new_and_preserves_validators_from_a_200() -> None:
    feed = source()
    responses = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one")), '"v1"', "old")})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=responses)
    responses.answers[feed.url] = FetchAnswer(304, b"", '"ignored"', "ignored")
    later = T0 + timedelta(days=31)
    result = services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=responses).results[0]
    assert (result.outcome, result.status_code, result.new_count, result.message()) == (
        FetchOutcome.NOTHING_NEW, 304, 0, "Không có bài mới",
    )  # fmt: skip
    assert responses.calls[-1] == (feed.url, '"v1"', "old")
    state = FetchState.objects.get(pk=feed.pk)
    assert (state.checked_at, state.etag, state.last_modified) == (later, '"v1"', "old")
    assert Item.objects.filter(source=feed, key="one").exists()


def test_304_ages_out_items_missing_from_the_unchanged_feed() -> None:
    feed = source()
    replies = FakeFetcher(
        {feed.url: FetchAnswer(200, rss(rss_item("removed"), rss_item("current")), '"v1"')}
    )
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=replies)
    replies.answers[feed.url] = FetchAnswer(200, rss(rss_item("current")), '"v2"')
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=replies)
    later = T0 + timedelta(days=31)
    replies.answers[feed.url] = FetchAnswer(304)
    services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=replies)
    (remaining,) = Item.objects.filter(source=feed)
    assert remaining.key == "current"
    assert remaining.last_seen_at == later


@pytest.mark.parametrize(
    ("answer", "outcome", "code", "message"),
    [
        *[
            (
                FetchAnswer(status),
                FetchOutcome.REFUSED,
                status,
                f"Trang từ chối cho app đọc RSS (lỗi {status}). "
                "Hãy tìm địa chỉ RSS khác của trang.",
            )
            for status in (401, 403, 429)
        ],
        *[
            (
                FetchAnswer(status),
                FetchOutcome.NOT_FOUND,
                status,
                f"Không tìm thấy RSS ở địa chỉ này (lỗi {status}). Hãy kiểm tra lại địa chỉ.",
            )
            for status in (404, 410)
        ],
        (FetchAnswer(500), FetchOutcome.HTTP_ERROR, 500, "Trang báo lỗi 500. Hãy thử lại sau."),
        (
            FetchFailed(FetchOutcome.NETWORK),
            FetchOutcome.NETWORK,
            None,
            "Không kết nối được tới trang (mạng lỗi hoặc trang không trả lời sau 20 giây).",
        ),
        (
            FetchFailed(FetchOutcome.TOO_LARGE),
            FetchOutcome.TOO_LARGE,
            None,
            "RSS lớn quá 5 MB nên app bỏ qua.",
        ),
        (
            FetchAnswer(200, b"<html></html>"),
            FetchOutcome.NOT_A_FEED,
            200,
            f"Địa chỉ này không phải RSS/Atom. {FORM_HELP}",
        ),
    ],
)
def test_failure_results_use_exact_message_and_keep_old_items(
    answer: FetchAnswer | FetchFailed, outcome: FetchOutcome, code: int | None, message: str
) -> None:
    feed = source()
    other = source(url=f"{FEED_URL}/other", name="Dòng tin")
    responses = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("old")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=responses)
    responses.answers = {feed.url: answer, other.url: FetchAnswer(200, rss(rss_item("new")))}
    later = T0 + timedelta(days=45)
    run = services.fetch_sources([], mode=PUBLIC, now=later, fetcher=responses)
    success, failure = run.results
    assert success.source_id == other.pk
    assert success.new_count == 1
    assert (failure.outcome, failure.status_code, failure.new_count) == (outcome, code, 0)
    assert failure.message() == message
    assert run.summary_text() == f"Đã lấy 2 nguồn: 1 bài mới. 1 nguồn lỗi — Nguồn thử: {message}"
    assert Item.objects.filter(source=feed, key="old").exists()
    state = FetchState.objects.get(pk=feed.pk)
    assert (state.checked_at, state.outcome, state.status_code) == (later, outcome, code)


def test_prune_uses_30_days_unseen_and_keeps_at_most_500_by_sort_date() -> None:
    feed = source()
    responses = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("old"), rss_item("recurs")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=responses)
    later = T0 + timedelta(days=30)
    responses.answers[feed.url] = FetchAnswer(200, rss(rss_item("recurs")))
    services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=responses)
    assert set(Item.objects.filter(source=feed).values_list("key", flat=True)) == {"recurs"}
    recent = [rss_item(f"recent-{n}") for n in range(499)]
    dated = (
        '<item><guid isPermaLink="false">very-old-date</guid><title>Old</title>'
        "<pubDate>Tue, 01 Dec 2020 08:00:00 GMT</pubDate></item>"
    )
    responses.answers[feed.url] = FetchAnswer(200, rss(rss_item("recurs"), *recent, dated))
    run = services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=later + timedelta(days=1), fetcher=responses
    )
    assert run.results[0].new_count == len(recent)
    assert Item.objects.filter(source=feed).count() == 500
    assert not Item.objects.filter(source=feed, key="very-old-date").exists()


def test_empty_ids_fetch_only_visible_live_sources_and_empty_run_has_guide() -> None:
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    trashed = source(url=f"{FEED_URL}/trash")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    responses = FakeFetcher()
    run = services.fetch_sources([], mode=PUBLIC, now=T0, fetcher=responses)
    assert run.summary_text() == "Chưa có nguồn tin nào. Hãy thêm ở Nguồn tin."
    assert not responses.calls
    public = source()
    responses.answers[public.url] = FetchAnswer(200, rss())
    run = services.fetch_sources([], mode=PUBLIC, now=T0, fetcher=responses)
    assert run.summary_text() == "Đã lấy 1 nguồn: 0 bài mới."
    assert responses.calls == [(public.url, "", "")]
    assert not FetchState.objects.filter(pk__in=[hidden.pk, trashed.pk]).exists()


def test_hidden_and_unknown_ids_stop_the_entire_fetch_before_network() -> None:
    public = source()
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    responses = FakeFetcher()
    for invalid in (hidden.pk, uuid4()):
        with pytest.raises(EntryNotFound):
            services.fetch_sources([public.pk, invalid], mode=PUBLIC, now=T0, fetcher=responses)
    assert not responses.calls
    assert not FetchState.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_fetch_run_drops_a_source_hidden_after_its_result_was_recorded() -> None:
    first = source(name="Nguồn CANARY-PRIVATE", now=T0 + timedelta(seconds=1))
    visible = source(url=f"{FEED_URL}/visible", name="Nguồn có thể xem")
    responses = FakeFetcher(
        {
            first.url: FetchAnswer(403),
            visible.url: FetchAnswer(200, rss(rss_item("one"))),
        }
    )
    logger = logging.getLogger(services.__name__)

    class HideAfterResult(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if isinstance(record.args, tuple) and record.args[0] == first.pk:
                transaction.on_commit(lambda: vault.set_sensitivity(
                    first.pk, mode=PRIVATE, now=T0, nsfw=True, override=None,
                ))  # fmt: skip

    handler = HideAfterResult()
    logger.addHandler(handler)
    try:
        run = services.fetch_sources([], mode=PUBLIC, now=T0, fetcher=responses)
    finally:
        logger.removeHandler(handler)
    assert FetchState.objects.get(pk=first.pk).status_code == 403
    assert [result.source_id for result in run.results] == [visible.pk]
    assert run.summary_text() == "Đã lấy 1 nguồn: 1 bài mới."


def test_changing_source_address_never_reuses_previous_sites_validators() -> None:
    feed = source()
    before = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one")), '"v1"', "old")})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=before)
    new_url = "https://different.test/news"
    later = T0 + timedelta(hours=1)
    services.update_source(feed.pk, mode=PUBLIC, now=later, changes={"url": new_url})
    after = FakeFetcher({new_url: FetchAnswer(200, rss())})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=after)
    assert after.calls == [(new_url, "", "")]
    assert not Item.objects.filter(source=feed, key="one").exists()


@pytest.mark.parametrize(
    "reply",
    [
        FetchAnswer(200, rss(rss_item("one", title="Tiêu đề trang mới"))),
        FetchAnswer(304),
        FetchAnswer(403),
        FetchFailed(FetchOutcome.NETWORK),
    ],
    ids=["200", "304", "403", "network"],
)
def test_fetch_after_address_change_deletes_old_items_and_keeps_other_sources_and_saved(
    reply: FetchAnswer | FetchFailed,
) -> None:
    feed = source(url="https://old.test/rss", name="Nguồn đổi")
    other = source(url="https://other.test/rss", name="Nguồn khác")
    initial = FakeFetcher(
        {
            feed.url: FetchAnswer(
                200,
                rss(rss_item("one", title="Tiêu đề cũ"), rss_item("two", title="Bài cũ khác")),
                '"v1"',
                "old",
            ),
            other.url: FetchAnswer(200, rss(rss_item("stay", title="Bài nguồn khác"))),
        }
    )
    services.fetch_sources([feed.pk, other.pk], mode=PUBLIC, now=T0, fetcher=initial)
    old_one = Item.objects.get(source=feed, key="one")
    (saved_id,) = services.save_items([old_one.pk], mode=PUBLIC, now=T0).saved

    new_url = "https://new.test/rss"
    later = T0 + timedelta(hours=1)
    services.update_source(feed.pk, mode=PUBLIC, now=later, changes={"url": new_url})

    services.fetch_sources([feed.pk], mode=PUBLIC, now=later, fetcher=FakeFetcher({new_url: reply}))

    assert not Item.objects.filter(source=feed, key="two").exists()
    if isinstance(reply, FetchAnswer) and reply.status == 200:
        reused = Item.objects.get(source=feed, key="one")
        assert reused.title == "Tiêu đề trang mới"
        assert selectors.get_source(feed.pk, mode=PUBLIC).item_count == 1
    else:
        assert not Item.objects.filter(source=feed).exists()
        assert selectors.get_source(feed.pk, mode=PUBLIC).item_count == 0
    assert selectors.get_article(saved_id, mode=PUBLIC).pk == saved_id
    assert list(
        selectors.list_items(mode=PUBLIC, source_id=other.pk).values_list("key", flat=True)
    ) == ["stay"]


def test_failed_fetch_of_unchanged_address_keeps_items_visible() -> None:
    feed = source()
    fetcher = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("keep", title="Giữ lại")))})
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0, fetcher=fetcher)
    fetcher.answers[feed.url] = FetchFailed(FetchOutcome.NETWORK)
    services.fetch_sources([feed.pk], mode=PUBLIC, now=T0 + timedelta(hours=1), fetcher=fetcher)
    assert list(selectors.list_items(mode=PUBLIC).values_list("key", flat=True)) == ["keep"]
    assert selectors.get_source(feed.pk, mode=PUBLIC).item_count == 1
