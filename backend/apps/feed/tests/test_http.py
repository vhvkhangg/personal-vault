from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from django.test import Client

from apps.feed import adapters
from apps.feed.adapters import FetchAnswer
from apps.feed.models import Article, Item, Source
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
from apps.vault.models import Tag
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

JSON = "application/json"
SOURCES = "/api/feed/sources"
ARTICLES = "/api/feed/articles"
ITEMS = "/api/feed/items"
FETCH = "/api/feed/fetch"
NAMES = [{"text": "Mục thử", "language": "vi"}]
pytestmark = pytest.mark.django_db


def in_section(path: str) -> str:
    return path.replace("/api/", "/api/nsfw/", 1)


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


@pytest.mark.parametrize("private_mode", [False, True])
def test_sources_and_articles_create_detail_patch_and_page(
    owner: Client, private_mode: bool
) -> None:
    if private_mode:
        unlock(owner)
    mode = PrivacyMode.PRIVATE if private_mode else PrivacyMode.PUBLIC
    source_data = {"names": NAMES, "url": FEED_URL}
    article_data = {"names": NAMES, "url": ARTICLE_URL, "summary": "Dữ liệu thử"}
    for path, payload, patch in (
        (SOURCES, source_data, {"url": f"{FEED_URL}/new"}),
        (ARTICLES, article_data, {"summary": " Tóm tắt mới ", "published_at": T0.isoformat()}),
    ):
        created = owner.post(path, payload, content_type=JSON)
        assert created.status_code == 201
        data = created.json()
        detail = f"{path}/{data['id']}"
        assert owner.get(detail).json() == data
        if path == SOURCES:
            assert {
                key: data[key] for key in ("checked_at", "outcome", "message", "item_count")
            } == {
                "checked_at": None,
                "outcome": None,
                "message": "Chưa lấy",
                "item_count": 0,
            }
        else:
            assert data["site"] == "example.test"
        updated = owner.patch(detail, patch, content_type=JSON)
        assert updated.status_code == 200
        assert owner.patch(detail, {}, content_type=JSON).json() == updated.json()
        assert owner.patch(detail, {"name": "extra"}, content_type=JSON).status_code == 422
        entry_id = UUID(data["id"])
        tag = Tag.objects.get(name="Cổ Trang")
        vault.set_favorite(entry_id, mode=mode, now=T0, favorite=True)
        vault.tag_entry(entry_id, tag.pk, mode=PrivacyMode.PRIVATE, now=T0)
        page = owner.get(path, {"tags": str(tag.pk), "favorite": "true", "limit": "1"}).json()
        assert page["count"] == 1
        assert page["items"][0]["id"] == data["id"]
        assert owner.get(path, {"limit": "1", "offset": "1"}).json()["items"] == []


@pytest.mark.parametrize("private_mode", [False, True])
def test_fetch_items_since_source_and_save_use_the_mode_of_the_path(
    owner: Client,
    monkeypatch: pytest.MonkeyPatch,
    private_mode: bool,
) -> None:
    fetch, sources, items = FETCH, SOURCES, ITEMS
    if private_mode:
        unlock(owner)
        fetch, sources, items = (in_section(path) for path in (FETCH, SOURCES, ITEMS))
        feed = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
        title = "Tin CANARY-PRIVATE"
    else:
        feed = source()
        title = "Tin thường"
    item = rss_item("one", title=title).replace(
        "</item>", "<pubDate>Mon, 14 Dec 2026 18:00:00 GMT</pubDate></item>"
    )
    fake = FakeFetcher({feed.url: FetchAnswer(200, rss(item))})
    monkeypatch.setattr(adapters, "feed_fetcher", lambda: fake)
    result = owner.post(fetch, {"source_ids": [str(feed.pk)]}, content_type=JSON)
    assert result.status_code == 200
    assert result.json() == {
        "summary": "Đã lấy 1 nguồn: 1 bài mới.",
        "results": [{
            "source_id": str(feed.pk), "outcome": "new", "message": "1 bài mới", "new_count": 1,
        }],
    }  # fmt: skip
    data = owner.get(f"{sources}/{feed.pk}").json()
    assert data["item_count"] == 1
    assert data["outcome"] == "new"
    assert data["checked_at"]
    page = owner.get(items, {"since": "2026-12-15", "source": str(feed.pk), "limit": "1"}).json()
    assert page["count"] == 1
    (item_data,) = page["items"]
    assert item_data == {
        "id": str(Item.objects.get().pk), "source_id": str(feed.pk), "title": title,
        "summary": "Tóm tắt thử", "url": ARTICLE_URL, "image_url": "",
        "published_at": "2026-12-14T18:00:00Z", "saved": False, "read": False,
    }  # fmt: skip
    assert owner.get(items, {"since": "2026-12-16"}).json()["count"] == 0
    saved = owner.post(f"{items}/save", {"item_ids": [item_data["id"]]}, content_type=JSON)
    if private_mode:  # a saved item becomes an article, which cannot be NSFW
        assert (saved.status_code, saved.json()) == (
            400,
            {"detail": vault.KindCannotBeNsfw.public_message},
        )
        assert not Article.objects.exists()
        return
    assert saved.status_code == 200
    (article_id,) = saved.json()["saved"]
    assert saved.json() == {
        "saved": [article_id],
        "already_saved": 0,
        "no_link": 0,
        "no_picture": 0,
        "message": "Đã lưu 1 bài.",
    }
    assert owner.get(f"{ARTICLES}/{article_id}").json()["name"] == title
    assert owner.get(ITEMS).json()["items"][0]["saved"] is True


def test_public_fetch_is_identical_with_hidden_sources_and_hidden_ids_look_missing(
    owner: Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    public = source()
    fake = FakeFetcher({public.url: FetchAnswer(200, rss())})
    monkeypatch.setattr(adapters, "feed_fetcher", lambda: fake)
    baseline = owner.post(FETCH, {"source_ids": []}, content_type=JSON).json()
    hidden = source(url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True)
    saved = article(name="Bài CANARY-PRIVATE", nsfw=True)
    assert owner.post(FETCH, {"source_ids": []}, content_type=JSON).json() == baseline
    assert fake.calls == [(public.url, "", ""), (public.url, "", "")]
    unlock(owner)
    fake.answers[hidden.url] = FetchAnswer(200, rss(rss_item("hidden", title="Bài CANARY-PRIVATE")))
    wanted = {"source_ids": [str(hidden.pk)]}
    assert owner.post(FETCH, wanted, content_type=JSON).status_code == 404
    assert owner.post(in_section(FETCH), wanted, content_type=JSON).status_code == 200
    assert owner.post("/api/privacy/lock").status_code == 204
    item_id = str(Item.objects.get(source=hidden).pk)
    for endpoint, record in ((SOURCES, hidden), (ARTICLES, saved)):
        for target in (record.pk, uuid4()):
            path = f"{endpoint}/{target}"
            for response in (
                owner.get(path),
                owner.patch(path, {"url": FEED_URL}, content_type=JSON),
            ):
                assert (response.status_code, response.json()) == (
                    404,
                    {"detail": "Không tìm thấy."},
                )
    for endpoint, field, targets in (
        (FETCH, "source_ids", [str(hidden.pk), str(uuid4())]),
        (f"{ITEMS}/save", "item_ids", [item_id, str(uuid4())]),
    ):
        for target in targets:
            response = owner.post(endpoint, {field: [target]}, content_type=JSON)
            assert (response.status_code, response.json()) == (404, {"detail": "Không tìm thấy."})
    assert owner.get(ITEMS, {"source": str(hidden.pk)}).json() == {"items": [], "count": 0}


def test_feed_module_search_and_dedup_find_names_summary_and_site(owner: Client) -> None:
    feed = source(name="Nguồn thực vật")
    saved = article(name="Bài thực vật", summary="Cẩm nang hoa tím", url="https://hoatim.test/a")
    article(name="Bài CANARY-PRIVATE", summary="Cẩm nang CANARY-PRIVATE", nsfw=True)
    for term, entry in (
        ("nguồn thực vật", feed),
        ("bài thực vật", saved),
        ("hoa tím", saved),
        ("hoatim", saved),
    ):
        response = owner.post(
            "/api/search/module", {"module": "feed", "text": term}, content_type=JSON
        )
        assert [row["id"] for row in response.json()["items"]] == [str(entry.pk)]
    for record, name in ((feed, "Nguồn thực vật"), (saved, "Bài thực vật")):
        dedup = owner.post("/api/dedup", {"kind": record.kind, "text": name}, content_type=JSON)
        assert dedup.status_code == 200
        assert str(record.pk).encode() in dedup.content


def test_feed_exports_have_exact_columns_vietnamese_order_and_visible_saved_rows(
    owner: Client,
) -> None:
    source(name="Đông", url=f"{FEED_URL}/east")
    first = source(name="Bắc")
    source(name="Nguồn CANARY-PRIVATE", url=f"{FEED_URL}/CANARY-PRIVATE", nsfw=True)
    saved = article(name="Tiêu đề thử", summary="Dòng một\nDòng hai", now=T0 + timedelta(hours=1))
    tag = Tag.objects.get(name="Cổ Trang")
    for record in (first, saved):
        vault.tag_entry(record.pk, tag.pk, mode=PrivacyMode.PRIVATE, now=T0)
        vault.set_favorite(record.pk, mode=PrivacyMode.PUBLIC, now=T0, favorite=True)
    from apps.feed import services

    services.update_article(saved.pk, mode=PrivacyMode.PUBLIC, now=T0, changes={"published_at": T0})
    article(name="Tiêu đề CANARY-PRIVATE", nsfw=True)

    def download(module: str) -> str:
        response = owner.get(f"/api/export/{module}")
        assert response.status_code == 200
        assert f"{module}.md" in response["Content-Disposition"]
        return response.content.decode()

    sources = download("feed-sources")
    assert "| Tên | Địa chỉ RSS | Tag | Yêu thích |" in sources
    assert sources.index("Bắc") < sources.index("Đông")
    assert "CANARY-PRIVATE" not in sources
    articles = download("articles")
    assert (
        "| Tiêu đề | Trang | Link | Ngày đăng | Tag | Yêu thích | Lưu lúc | Tóm tắt |" in articles
    )
    row = f"| Tiêu đề thử | example.test | {ARTICLE_URL} | 15/12/2026 | Cổ Trang |"
    assert f"{row} ★ | 15/12/2026 | Dòng một Dòng hai |" in articles
    assert "CANARY-PRIVATE" not in articles


@pytest.mark.parametrize(
    ("path", "model", "url"),
    [(SOURCES, Source, FEED_URL), (ARTICLES, Article, ARTICLE_URL)],
)
def test_create_feed_entries_refuse_unknown_keys_and_the_nsfw_mark(
    owner: Client, path: str, model: type[Source] | type[Article], url: str
) -> None:
    for unlocked in (False, True):
        if unlocked:
            unlock(owner)
        for key in ("nsfw", "urls"):
            body = {"names": NAMES, "url": url, key: True}
            assert owner.post(path, body, content_type=JSON).status_code == 422
    assert not model.objects.exists()


def test_http_hides_old_items_after_address_change_until_restored(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_url = FEED_URL
    new_url = "https://moved.test/rss"
    feed = source(url=old_url)
    fake = FakeFetcher({old_url: FetchAnswer(200, rss(rss_item("old", title="Bài cũ")))})
    monkeypatch.setattr(adapters, "feed_fetcher", lambda: fake)
    assert owner.post(FETCH, {"source_ids": [str(feed.pk)]}, content_type=JSON).status_code == 200
    old_item_id = str(Item.objects.get(source=feed, key="old").pk)

    patched = owner.patch(f"{SOURCES}/{feed.pk}", {"url": new_url}, content_type=JSON)
    assert patched.status_code == 200
    assert patched.json()["item_count"] == 0
    assert patched.json()["checked_at"] is None
    assert patched.json()["outcome"] is None
    assert patched.json()["message"] == "Chưa lấy"
    detail = owner.get(f"{SOURCES}/{feed.pk}").json()
    assert (detail["item_count"], detail["checked_at"], detail["outcome"], detail["message"]) == (
        0,
        None,
        None,
        "Chưa lấy",
    )
    listed = owner.get(SOURCES).json()["items"][0]
    assert (listed["checked_at"], listed["outcome"], listed["message"]) == (
        None,
        None,
        "Chưa lấy",
    )
    assert owner.get(ITEMS).json() == {"items": [], "count": 0}
    assert (
        owner.post(f"{ITEMS}/save", {"item_ids": [old_item_id]}, content_type=JSON).status_code
        == 404
    )

    restored = owner.patch(f"{SOURCES}/{feed.pk}", {"url": old_url}, content_type=JSON)
    assert restored.status_code == 200
    assert restored.json()["item_count"] == 1
    assert restored.json()["checked_at"] is not None
    assert restored.json()["outcome"] == "new"
    assert restored.json()["message"] == "1 bài mới"
    assert [row["id"] for row in owner.get(ITEMS).json()["items"]] == [old_item_id]


def test_trash_restore_api_refuses_duplicate_source_address_with_400(owner: Client) -> None:
    from apps.vault.models import SyncChange

    first = source(url=FEED_URL)
    vault.trash_entry(first.pk, mode=PrivacyMode.PRIVATE, now=T0)
    source(url=FEED_URL, name="Nguồn khác")
    before = SyncChange.objects.count()
    refused = owner.post(f"/api/trash/{first.pk}/restore")
    assert refused.status_code == 400
    assert refused.json() == {"detail": "Đã có nguồn tin với địa chỉ này."}
    first.refresh_from_db()
    assert first.deleted_at is not None
    assert SyncChange.objects.count() == before


def test_api_articles_and_items_return_stripped_links(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    short_url = "https://vnexpress.net/bao-so-9-1234567.html"
    created = owner.post(
        ARTICLES,
        {"names": NAMES, "url": f"{short_url}#vn_source=Home&vn_medium=Item-1"},
        content_type=JSON,
    )
    assert created.status_code == 201
    assert created.json()["url"] == short_url
    assert created.json()["site"] == "vnexpress.net"

    article_id = created.json()["id"]
    patched = owner.patch(
        f"{ARTICLES}/{article_id}",
        {"url": "https://example.test/bai?id=5&zarsrc=30&utm_source=zalo"},
        content_type=JSON,
    )
    assert patched.status_code == 200
    assert patched.json()["url"] == "https://example.test/bai?id=5"

    feed = source()
    fake = FakeFetcher(
        {
            feed.url: FetchAnswer(
                200,
                rss(rss_item("one", url="https://example.test/bai?id=5&utm_source=rss")),
            )
        }
    )
    monkeypatch.setattr(adapters, "feed_fetcher", lambda: fake)
    assert owner.post(FETCH, {"source_ids": [str(feed.pk)]}, content_type=JSON).status_code == 200
    (item,) = owner.get(ITEMS).json()["items"]
    assert item["url"] == "https://example.test/bai?id=5"
    assert item["saved"] is True
