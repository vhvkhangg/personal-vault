from datetime import datetime, timedelta
from unicodedata import normalize

import pytest
from django.contrib import messages
from django.test import Client

from apps.feed import adapters, services
from apps.feed.adapters import FetchAnswer
from apps.feed.models import Article, Item, Source
from apps.feed.tests.factories import ARTICLE_URL, FEED_URL, T0, FakeFetcher, rss, rss_item, source
from apps.vault import services as vault
from apps.vault.models import Tag
from shared.privacy import PrivacyMode
from tests.helpers import change_token, form_token, make_owner_client, unlock

SOURCES = "/admin/feed/source/"
ITEMS = "/admin/feed/item/"
ARTICLES = "/admin/feed/article/"
FETCH_ALL = f"{ITEMS}fetch-all/"
PRIVATE = PrivacyMode.PRIVATE
pytestmark = pytest.mark.django_db


@pytest.fixture(params=["without the PIN", "with the PIN"])
def owner(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Client:
    class FrozenClock:
        def now(self) -> datetime:
            return T0

    monkeypatch.setattr(vault, "clock", FrozenClock())
    client = make_owner_client()
    if request.param == "with the PIN":
        unlock(client)
    return client


def test_empty_admin_lists_and_read_only_item_controls(owner: Client) -> None:
    page = owner.get(ITEMS)
    html = page.content.decode()
    assert page.status_code == 200
    assert "0 bài mới. Thêm nguồn tin rồi bấm Lấy bài mới từ mọi nguồn." in html
    assert f'<form method="post" action="{FETCH_ALL}">' in html
    assert "csrfmiddlewaretoken" in html
    assert f"{ITEMS}add/" not in html
    sources = owner.get(SOURCES).content.decode()
    assert "0 nguồn tin" in sources
    assert f"{SOURCES}add/" in sources
    assert owner.get(f"{ITEMS}add/").status_code == 403
    assert owner.get(FETCH_ALL).status_code == 405


def test_source_result_says_never_fetched_before_the_first_request(owner: Client) -> None:
    source()
    html = owner.get(SOURCES).content.decode()
    assert '<td class="field-result">Chưa lấy</td>' in html


@pytest.mark.django_db(transaction=True)
def test_source_add_and_new_address_fetch_after_save_and_keep_failure_warning(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    next_url = f"{FEED_URL}/different"
    items = rss(
        rss_item("one").replace(
            "</item>", "<pubDate>Tue, 15 Dec 2026 09:12:00 +0700</pubDate></item>"
        )
    )
    fetcher = FakeFetcher(
        {
            FEED_URL: FetchAnswer(200, items, "v1", "old"),
            next_url: FetchAnswer(403),
        }
    )
    monkeypatch.setattr(adapters, "feed_fetcher", lambda: fetcher)
    form = owner.get(f"{SOURCES}add/").context["adminform"].form
    assert list(form.fields) == ["name", "url", "tags", "favorite"]
    assert form.fields["name"].label == "Tên"
    assert form.fields["name"].help_text == "Ví dụ: VnExpress \N{EN DASH} Mới nhất."

    added = owner.post(f"{SOURCES}add/", {"name": "Nguồn thử", "url": FEED_URL})
    assert added.status_code == 302
    assert fetcher.calls == [(FEED_URL, "", "")]
    page = owner.get(SOURCES)
    lines = [str(message) for message in messages.get_messages(page.wsgi_request)]
    assert lines[-1] == "Nguồn thử: 1 bài mới."
    html = page.content.decode()
    for text in (
        "Địa chỉ RSS",
        "Lấy lần cuối",
        "Kết quả",
        "Số bài",
        "15/12/2026 09:30",
        "1 bài mới",
    ):
        assert text in html

    feed = Source.objects.get()
    change = f"{SOURCES}{feed.pk}/change/"
    change_page = owner.get(change)
    editor = change_page.context["adminform"]
    read_only = {getattr(field, "__name__", field) for field in editor.readonly_fields}
    assert read_only == {"checked", "result", "item_count", "entry_box"}  # `vault.entry_boxes`
    renamed = owner.post(
        change, {**form_token(change_page), "name": "Nguồn đổi tên", "url": f" {FEED_URL} "}
    )
    assert renamed.status_code == 302
    assert len(fetcher.calls) == 1
    moved = owner.post(
        change, {**change_token(owner, change), "name": "Nguồn đổi tên", "url": next_url}
    )
    assert moved.status_code == 302
    assert fetcher.calls[-1] == (next_url, "", "")
    status = owner.get(SOURCES)
    line = list(messages.get_messages(status.wsgi_request))[-1]
    assert line.level == messages.WARNING
    assert str(line) == (
        "Nguồn đổi tên: Trang từ chối cho app đọc RSS (lỗi 403). "
        "Hãy tìm địa chỉ RSS khác của trang."
    )
    feed.refresh_from_db()
    assert feed.url == next_url
    assert Item.objects.filter(source=feed).count() == 0


def test_item_list_filters_searches_links_and_supports_save_action(owner: Client) -> None:
    feed = source()
    other = source(url=f"{FEED_URL}/other", name="Nguồn khác")
    post = rss_item("one", summary="Văn bản đặc biệt").replace(
        "</item>", "<pubDate>Tue, 15 Dec 2026 09:12:00 +0700</pubDate></item>"
    )
    body = rss(post, rss_item("no-link", title="Tin chưa có link", url=""))
    fake = FakeFetcher(
        {
            feed.url: FetchAnswer(200, body),
            other.url: FetchAnswer(200, rss(rss_item("other", title="Tin nguồn khác"))),
        }
    )
    services.fetch_sources([], mode=PRIVATE, now=T0, fetcher=fake)
    item = Item.objects.get(source=feed, key="one")
    page = owner.get(ITEMS)
    html = page.content.decode()
    assert page.context["cl"].list_per_page == 100
    assert page.context["cl"].date_hierarchy is None
    for text in (
        "Nguồn",
        "Tóm tắt",
        "Ngày đăng",
        "Đã lưu",
        "15/12/2026 09:12",
        "Hôm nay",
        "7 ngày qua",
        "Tháng này",
        "Tin chưa có link",
    ):
        assert text in html
    assert f'<a href="{ARTICLE_URL}" target="_blank" rel="noopener noreferrer">Bài thử</a>' in html
    readonly = owner.get(f"{ITEMS}{item.pk}/change/")
    assert readonly.context["has_change_permission"] is False
    assert owner.post(f"{ITEMS}{item.pk}/delete/").status_code == 403
    search_path = f"{ITEMS}?nguon={feed.pk}"
    searched = owner.post(search_path, {"_feed_search": "1", "search": "đặc biệt"}, follow=True)
    assert searched.redirect_chain == [(search_path, 302)]
    assert list(searched.context["cl"].result_list) == [item]
    assert "q=" not in searched.content.decode()
    filtered = owner.get(search_path)
    assert list(filtered.context["cl"].result_list) == [item]
    assert owner.post(ITEMS, {"_feed_search": "1", "search": ""}).status_code == 302
    today = owner.get(ITEMS, {"ngay-dang": "today"}).context["cl"].result_list
    assert {row.key for row in today} == {"one", "no-link", "other"}
    for expected in ("Đã lưu 1 bài.", "Chưa lưu bài nào. 1 bài đã lưu từ trước, bỏ qua."):
        response = owner.post(
            ITEMS, {"action": "save_selected", "_selected_action": str(item.pk)}, follow=True
        )
        assert expected in response.content.decode()
    assert "✓" in owner.get(ITEMS).content.decode()
    assert "Mở bài" in owner.get(ARTICLES).content.decode()


@pytest.mark.parametrize("term", ["đà nẵng", normalize("NFD", "Đà Nẵng")])
def test_item_admin_search_matches_vietnamese_case_and_decomposed_input(
    owner: Client, term: str
) -> None:
    feed = source()
    body = rss(rss_item("matching", title="Đà Nẵng"), rss_item("other", title="Tin khác"))
    services.fetch_sources(
        [feed.pk], mode=PRIVATE, now=T0, fetcher=FakeFetcher({feed.url: FetchAnswer(200, body)})
    )

    searched = owner.post(ITEMS, {"_feed_search": "1", "search": term}, follow=True)

    assert [row.key for row in searched.context["cl"].result_list] == ["matching"]


def test_post_fetch_all_and_source_selection_use_the_services(
    owner: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feed = source()
    other = source(url=f"{FEED_URL}/other", name="Dòng tin")
    fake = FakeFetcher(
        {
            feed.url: FetchAnswer(200, rss(rss_item("one"))),
            other.url: FetchAnswer(403),
        }
    )
    monkeypatch.setattr(adapters, "feed_fetcher", lambda: fake)
    selected = owner.post(
        SOURCES, {"action": "fetch_selected", "_selected_action": str(feed.pk)}, follow=True
    )
    assert "Đã lấy 1 nguồn: 1 bài mới." in selected.content.decode()
    assert fake.calls == [(feed.url, "", "")]
    filtered = owner.post(
        ITEMS, {"_feed_search": "1", "search": "Không có cụm từ này"}, follow=True
    )
    assert not filtered.context["cl"].result_list
    fake.answers[feed.url] = FetchAnswer(
        200, rss(rss_item("one"), rss_item("new", title="Bài vừa đến"))
    )
    fetched = owner.post(FETCH_ALL, follow=True)
    html = fetched.content.decode()
    assert "Đã lấy 2 nguồn: 1 bài mới. 1 nguồn lỗi — Dòng tin:" in html
    assert "Bài vừa đến" in html
    assert {url for url, _, _ in fake.calls} == {feed.url, other.url}


def test_admin_search_and_fetch_all_require_csrf(owner: Client) -> None:
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.cookies.update(owner.cookies)
    search_url = f"{ITEMS}?q=Ti%C3%AAu%20%C4%91%E1%BB%81%20th%E1%BB%AD"
    rejected = csrf_client.get(search_url)
    assert rejected.status_code == 302
    assert rejected["Location"] == ITEMS
    assert (
        csrf_client.post(ITEMS, {"_feed_search": "1", "search": "Tiêu đề thử"}).status_code == 403
    )
    assert csrf_client.post(FETCH_ALL).status_code == 403


def test_lock_hides_the_previous_item_search_term(owner: Client) -> None:
    unlock(owner)
    term = "Tiêu đề tìm CANARY-PRIVATE"
    searched = owner.post(ITEMS, {"_feed_search": "1", "search": term}, follow=True)
    assert term in searched.content.decode()
    assert owner.post("/api/privacy/lock").status_code == 204
    closed = owner.get(ITEMS)
    assert closed.status_code == 200
    assert term not in closed.content.decode()


def test_manual_article_form_shows_exact_errors_and_saves_tags_and_favourite(owner: Client) -> None:
    add = f"{ARTICLES}add/"
    form = owner.get(add).context["adminform"].form
    assert list(form.fields) == [
        "name",
        "url",
        "summary",
        "published_at",
        "tags",
        "favorite",
    ]
    assert form.fields["name"].help_text == "Ví dụ: Cách SQLite lưu dữ liệu."
    assert form.fields["summary"].widget.attrs["rows"] == 5
    invalid = owner.post(
        add, {"name": "Bài thử", "url": "ftp://example.test", "summary": "x" * 601}
    )
    errors = invalid.context["adminform"].form.errors
    assert errors["url"] == [
        "Link phải bắt đầu bằng http:// hoặc https://, ví dụ: https://example.com/bai-viet."
    ]
    assert errors["summary"] == ["Tóm tắt dài quá 600 ký tự."]
    assert not Article.objects.exists()
    tag = Tag.objects.get(name="HE")
    owner.post(add, {"name": "Bài thử", "url": ARTICLE_URL, "favorite": "on", "tags": [tag.pk]})
    (saved,) = Article.objects.all()
    assert saved.favorite
    assert saved.tag_links.get().tag_id == tag.pk
    assert saved.summary == ""
    assert saved.published_at is None
    html = owner.get(ARTICLES).content.decode()
    assert f'<a href="{ARTICLE_URL}" target="_blank" rel="noopener noreferrer">Mở bài</a>' in html
    assert "example.test" in html
    assert "★" in html
    assert "15/12/2026 09:30" in html
    assert owner.post(f"{ARTICLES}{saved.pk}/delete/", {"post": "yes"}).status_code == 302
    saved.refresh_from_db()
    assert saved.deleted_at is not None


def test_source_admin_trashes_and_restoring_brings_back_existing_items(owner: Client) -> None:
    feed = source()
    fake = FakeFetcher({feed.url: FetchAnswer(200, rss(rss_item("one")))})
    services.fetch_sources([feed.pk], mode=PRIVATE, now=T0, fetcher=fake)
    assert owner.post(f"{SOURCES}{feed.pk}/delete/", {"post": "yes"}).status_code == 302
    assert "0 bài mới." in owner.get(ITEMS).content.decode()
    vault.restore_entry(feed.pk, mode=PRIVATE, now=T0 + timedelta(seconds=1))
    assert "Bài thử" in owner.get(ITEMS).content.decode()


def test_admin_lists_hide_items_of_a_moved_source_until_address_is_put_back(owner: Client) -> None:
    old_url = FEED_URL
    new_url = "https://moved.test/rss"
    feed = source(url=old_url)
    fake = FakeFetcher({old_url: FetchAnswer(200, rss(rss_item("old", title="Bài trang cũ")))})
    services.fetch_sources([feed.pk], mode=PRIVATE, now=T0, fetcher=fake)
    assert "Bài trang cũ" in owner.get(ITEMS).content.decode()

    services.update_source(feed.pk, mode=PRIVATE, now=T0, changes={"url": new_url})
    items_html = owner.get(ITEMS).content.decode()
    assert "Bài trang cũ" not in items_html
    assert "0 bài mới." in items_html
    source_page = owner.get(SOURCES)
    source_list = source_page.context["cl"].result_list
    assert [row.item_count for row in source_list] == [0]
    source_html = source_page.content.decode()
    assert "1 bài mới" not in source_html
    assert "15/12/2026" not in source_html
    assert source_html.count("Chưa lấy") >= 2
    change_html = owner.get(f"{SOURCES}{feed.pk}/change/").content.decode()
    assert "1 bài mới" not in change_html
    assert change_html.count("Chưa lấy") >= 2

    services.update_source(feed.pk, mode=PRIVATE, now=T0, changes={"url": old_url})
    assert "Bài trang cũ" in owner.get(ITEMS).content.decode()
    restored_page = owner.get(SOURCES)
    assert [row.item_count for row in restored_page.context["cl"].result_list] == [1]
    assert "1 bài mới" in restored_page.content.decode()


def test_article_add_form_strips_vnexpress_link_shows_new_help_and_item_opens_short_link(
    owner: Client,
) -> None:
    short_url = "https://vnexpress.net/bao-so-9-1234567.html"
    add = f"{ARTICLES}add/"
    add_page = owner.get(add)
    expected_help = "Ví dụ: https://example.com/bai-viet. App tự bỏ đuôi theo dõi như ?utm_source=…"
    assert add_page.context["adminform"].form.fields["url"].help_text == expected_help
    assert expected_help in add_page.content.decode()

    response = owner.post(
        add,
        {"name": "Bão số 9", "url": f"{short_url}#vn_source=Home&vn_medium=Item-1"},
    )
    assert response.status_code == 302
    saved = Article.objects.get()
    assert saved.url == short_url
    assert saved.site == "vnexpress.net"

    feed = source()
    fake = FakeFetcher(
        {
            feed.url: FetchAnswer(
                200,
                rss(rss_item("bao", title="Bão số 9", url=f"{short_url}?utm_source=rss")),
            )
        }
    )
    services.fetch_sources([feed.pk], mode=PRIVATE, now=T0, fetcher=fake)
    items_html = owner.get(ITEMS).content.decode()
    assert (
        f'<a href="{short_url}" target="_blank" rel="noopener noreferrer">Bão số 9</a>'
        in items_html
    )
    assert "utm_source" not in items_html
    assert "✓" in items_html
