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
from apps.vault.models import SyncChange, Tag
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

JSON = "application/json"
SOURCES = "/api/feed/sources"
ARTICLES = "/api/feed/articles"
ITEMS = "/api/feed/items"
FETCH = "/api/feed/fetch"
NAMES = [{"text": "Mục thử", "language": "vi"}]
pytestmark = pytest.mark.django_db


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
    access = {"sensitivity_override": "PRIVATE"} if private_mode else {}
    source_data = {"names": NAMES, "url": FEED_URL, **access}
    article_data = {"names": NAMES, "url": ARTICLE_URL, "summary": "Dữ liệu thử", **access}
    if private_mode:
        source_data["names"] = article_data["names"] = [
            {"text": "Mục CANARY-PRIVATE", "language": "vi"}
        ]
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
def test_fetch_items_since_source_and_save_use_the_session_mode(
    owner: Client,
    monkeypatch: pytest.MonkeyPatch,
    private_mode: bool,
) -> None:
    if private_mode:
        unlock(owner)
        feed = source(
            url=f"{FEED_URL}/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE",
            override=Sensitivity.PRIVATE,
        )  # fmt: skip
        title = "Tin CANARY-PRIVATE"
    else:
        feed = source()
        title = "Tin công khai"
    item = rss_item("one", title=title).replace(
        "</item>", "<pubDate>Mon, 14 Dec 2026 18:00:00 GMT</pubDate></item>"
    )
    fake = FakeFetcher({feed.url: FetchAnswer(200, rss(item))})
    monkeypatch.setattr(adapters, "feed_fetcher", lambda: fake)
    result = owner.post(FETCH, {"source_ids": [str(feed.pk)]}, content_type=JSON)
    assert result.status_code == 200
    assert result.json() == {
        "summary": "Đã lấy 1 nguồn: 1 bài mới.",
        "results": [{
            "source_id": str(feed.pk), "outcome": "new", "message": "1 bài mới", "new_count": 1,
        }],
    }  # fmt: skip
    data = owner.get(f"{SOURCES}/{feed.pk}").json()
    assert data["item_count"] == 1
    assert data["outcome"] == "new"
    assert data["checked_at"]
    page = owner.get(ITEMS, {"since": "2026-12-15", "source": str(feed.pk), "limit": "1"}).json()
    assert page["count"] == 1
    (item_data,) = page["items"]
    assert item_data == {
        "id": str(Item.objects.get().pk), "source_id": str(feed.pk), "title": title,
        "summary": "Tóm tắt thử", "url": ARTICLE_URL,
        "published_at": "2026-12-14T18:00:00Z", "saved": False,
    }  # fmt: skip
    assert owner.get(ITEMS, {"since": "2026-12-16"}).json()["count"] == 0
    saved = owner.post(f"{ITEMS}/save", {"item_ids": [item_data["id"]]}, content_type=JSON)
    assert saved.status_code == 200
    (article_id,) = saved.json()["saved"]
    assert saved.json() == {
        "saved": [article_id],
        "already_saved": 0,
        "no_link": 0,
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
    saved = article(name="Bài CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    assert owner.post(FETCH, {"source_ids": []}, content_type=JSON).json() == baseline
    assert fake.calls == [(public.url, "", ""), (public.url, "", "")]
    unlock(owner)
    fake.answers[hidden.url] = FetchAnswer(200, rss(rss_item("hidden", title="Bài CANARY-PRIVATE")))
    assert owner.post(FETCH, {"source_ids": [str(hidden.pk)]}, content_type=JSON).status_code == 200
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
    article(
        name="Bài CANARY-PRIVATE", summary="Cẩm nang CANARY-PRIVATE", override=Sensitivity.PRIVATE
    )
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
    article(name="Tiêu đề CANARY-PRIVATE", override=Sensitivity.PRIVATE)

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
def test_create_feed_entries_refuse_unknown_keys_and_create_private_in_one_step(
    owner: Client, path: str, model: type[Source] | type[Article], url: str
) -> None:
    base = {"names": [{"text": "Mục CANARY-PRIVATE", "language": "vi"}], "url": url}
    pin = owner.post(path, {**base, "sensitivity_override": "PUBLIC"}, content_type=JSON)
    assert (pin.status_code, pin.json()) == (
        400,
        {"detail": vault.PublicModeCanOnlyHide.public_message},
    )
    typo = owner.post(path, {**base, "sensitivity_overide": "PRIVATE"}, content_type=JSON)
    assert typo.status_code == 422
    assert not model.objects.exists()

    unlock(owner)
    created = owner.post(path, {**base, "sensitivity_override": "PRIVATE"}, content_type=JSON)
    assert created.status_code == 201
    entry_id = created.json()["id"]
    assert created.json()["sensitivity"] == "PRIVATE"
    record = model.objects.get(pk=entry_id)
    assert record.sensitivity_override == Sensitivity.PRIVATE
    assert SyncChange.objects.filter(entity_id=record.pk).count() == 2
    assert owner.post("/api/privacy/lock").status_code == 204
    assert owner.get(f"{path}/{entry_id}").status_code == 404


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
    assert owner.get(f"{SOURCES}/{feed.pk}").json()["item_count"] == 0
    assert owner.get(ITEMS).json() == {"items": [], "count": 0}
    assert (
        owner.post(f"{ITEMS}/save", {"item_ids": [old_item_id]}, content_type=JSON).status_code
        == 404
    )

    restored = owner.patch(f"{SOURCES}/{feed.pk}", {"url": old_url}, content_type=JSON)
    assert restored.status_code == 200
    assert restored.json()["item_count"] == 1
    assert [row["id"] for row in owner.get(ITEMS).json()["items"]] == [old_item_id]
