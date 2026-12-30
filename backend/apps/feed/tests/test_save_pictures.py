""" "Lưu bài" keeps the picture of the article (docs/modules/small-gaps.md → 5. Feeds)."""

import logging
import re
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from shutil import rmtree
from threading import Event, Lock
from time import monotonic, sleep
from typing import Any
from uuid import UUID

import pytest
from django.db import connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.feed import adapters, selectors, services
from apps.feed.adapters import FetchAnswer, PictureFetcher, PictureRefused
from apps.feed.models import Article, Item
from apps.feed.tests.factories import T0, FakeFetcher, FakePictures, article, rss, rss_item, source
from apps.media import selectors as media_reads
from apps.media import services as media
from apps.media.models import Media
from apps.media.tests.factories import configure_drive, picture_bytes, upload
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode
from tests.helpers import FakeClock, make_owner_client

PUBLIC = PrivacyMode.PUBLIC
ITEMS, ARTICLES = "/admin/feed/item/", "/admin/feed/article/"
SAVE = "/api/feed/items/save"
CDN = "https://img.example.test"
LATER = T0 + timedelta(hours=1)
pytestmark = pytest.mark.django_db


@pytest.fixture
def drive(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return configure_drive(settings, tmp_path / "drive", monkeypatch)


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Client:
    monkeypatch.setattr(vault, "clock", FakeClock(LATER))
    return make_owner_client()


def fetched(**pictures: str) -> list[UUID]:
    """One fetched article for each `key=address of its picture`, in this order."""
    feed = source()
    items = [
        rss_item(key, title=f"Tin {key}", url=f"https://example.test/{key}", picture=picture)
        for key, picture in pictures.items()
    ]
    services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=T0,
        fetcher=FakeFetcher({feed.url: FetchAnswer(200, rss(*items))}),
    )  # fmt: skip
    return [Item.objects.get(key=key).pk for key in pictures]


def save(ids: list[UUID], pictures: PictureFetcher) -> services.SaveResult:
    result = services.save_items(ids, mode=PUBLIC, now=LATER)
    return services.save_pictures(result, mode=PUBLIC, now=LATER, fetcher=pictures)


# --- kept --------------------------------------------------------------------------------


@pytest.mark.usefixtures("drive")
def test_the_picture_becomes_the_main_image_like_one_added_by_hand() -> None:
    ids = fetched(one=f"{CDN}/a.png")
    data = picture_bytes()
    pictures = FakePictures({f"{CDN}/a.png": data})
    result = save(ids, pictures)
    assert (result.no_picture, result.message()) == (0, "Đã lưu 1 bài.")
    assert pictures.calls == [f"{CDN}/a.png"]
    (saved_id,) = result.saved
    (kept,) = media_reads.list_media(saved_id, mode=PUBLIC)
    assert (kept.is_primary, kept.caption, kept.created_at) == (True, "", LATER)
    assert media.read_picture(kept.pk, mode=PUBLIC, small=False).data == data
    by_hand = article(url="https://example.test/by-hand")
    (added,) = media.add_media(by_hand.pk, mode=PUBLIC, files=[upload(data=data)], now=LATER)

    def changes(row: Media) -> list[tuple[str, str]]:
        return list(SyncChange.objects.filter(entity_id=row.pk).values_list("entity", "operation"))

    assert changes(kept) == changes(added) != []


def test_the_files_are_sealed_and_open_with_the_network_off(drive: Path) -> None:
    data = picture_bytes()
    (saved_id,) = save(fetched(one=f"{CDN}/a.png"), FakePictures({f"{CDN}/a.png": data})).saved
    files = [path for path in drive.rglob("*") if path.is_file()]
    assert len(files) == 2
    assert all(data not in path.read_bytes() for path in files)
    (kept,) = media_reads.list_media(saved_id, mode=PUBLIC)
    assert media.read_picture(kept.pk, mode=PUBLIC, small=True).content_type == "image/webp"


@pytest.mark.usefixtures("drive")
def test_two_articles_may_have_the_same_picture() -> None:
    ids = fetched(one=f"{CDN}/a.png", two=f"{CDN}/a.png")
    result = save(ids, FakePictures({f"{CDN}/a.png": picture_bytes()}))
    assert (len(result.saved), result.no_picture) == (2, 0)
    for saved_id in result.saved:
        assert len(media_reads.list_media(saved_id, mode=PUBLIC)) == 1


@pytest.mark.usefixtures("drive")
def test_an_article_already_saved_loads_nothing_again() -> None:
    ids = fetched(one=f"{CDN}/a.png")
    pictures = FakePictures({f"{CDN}/a.png": picture_bytes()})
    save(ids, pictures)
    again = save(ids * 2, pictures)
    assert again.message() == "Chưa lưu bài nào. 1 bài đã lưu từ trước, bỏ qua."
    assert len(pictures.calls) == Media.objects.count() == 1


def test_an_article_without_a_picture_is_not_counted_and_needs_no_folder() -> None:
    result = save(fetched(one="", two=""), FakePictures())
    assert (result.no_picture, result.message()) == (0, "Đã lưu 2 bài.")


@pytest.mark.usefixtures("drive")
def test_an_article_added_by_hand_gets_no_picture() -> None:
    fetched(one=f"{CDN}/a.png")
    article(url="https://example.test/one")
    assert not Media.objects.exists()


# --- failures ----------------------------------------------------------------------------


def folder_gone(drive: Path) -> None:
    rmtree(drive.parent)


@pytest.mark.parametrize(
    ("answer", "before", "error"),
    [
        (OSError("https://img.example.test/a.png"), None, "OSError"),
        (TimeoutError(), None, "TimeoutError"),
        (PictureRefused(), None, "PictureRefused"),
        (RuntimeError("Tin one"), None, "RuntimeError"),
        (b"<html>no picture</html>", None, "NotAPicture"),
        (b"", None, "NotAPicture"),
        (picture_bytes()[:60], None, "DamagedPicture"),
        (picture_bytes(size=(8001, 8000)), None, "TooManyPixels"),
        (picture_bytes(), folder_gone, "SyncFolderFailed"),
    ],
)  # fmt: skip
def test_a_picture_that_fails_keeps_the_article_and_says_so(
    drive: Path, caplog: pytest.LogCaptureFixture,
    answer: bytes | Exception, before: Callable[[Path], None] | None, error: str,
) -> None:  # fmt: skip
    ids = fetched(one=f"{CDN}/a.png", two=f"{CDN}/none.png", three="")
    good = {f"{CDN}/none.png": picture_bytes(color="blue")} if before is None else {}
    if before is not None:
        before(drive)
    with caplog.at_level(logging.DEBUG):
        result = save(ids, FakePictures({f"{CDN}/a.png": answer, **good}))
    failed = 1 if before is None else 2
    assert result.no_picture == failed
    assert result.message() == f"Đã lưu 3 bài. {failed} bài không lưu được ảnh."
    assert selectors.list_articles(mode=PUBLIC).count() == 3
    assert Media.objects.count() == 2 - failed
    assert f"article {result.saved[0]} saved without its picture ({error})" in caplog.text
    for told in ("example.test", "a.png", "Tin one", "one"):
        assert not re.search(rf"\b{re.escape(told)}\b", caplog.text)


def test_sync_not_turned_on_keeps_the_article_and_says_so() -> None:
    result = save(
        fetched(one=f"{CDN}/a.png", two=f"{CDN}/a.png"),
        FakePictures({f"{CDN}/a.png": picture_bytes()}),
    )
    assert result.message() == "Đã lưu 2 bài. 2 bài không lưu được ảnh."
    assert Article.objects.count() == 2


@pytest.mark.usefixtures("drive")
def test_the_order_of_the_message_parts() -> None:
    ids = fetched(one=f"{CDN}/a.png", two=f"{CDN}/b.png")
    no_link = fetched_without_link()
    save(ids[:1], FakePictures({f"{CDN}/a.png": picture_bytes()}))
    result = save([*ids, no_link], FakePictures({f"{CDN}/b.png": OSError()}))
    assert result.message() == (
        "Đã lưu 1 bài. 1 bài đã lưu từ trước, bỏ qua. "
        "1 bài không có link nên không lưu được. 1 bài không lưu được ảnh."
    )


def fetched_without_link() -> UUID:
    feed = source(url="https://example.test/other-feed", name="Nguồn khác")
    body = rss(rss_item("no-link", url="", picture=f"{CDN}/c.png"))
    services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=T0, fetcher=FakeFetcher({feed.url: FetchAnswer(200, body)})
    )
    return Item.objects.get(key="no-link").pk


@pytest.mark.usefixtures("drive")
def test_what_has_not_come_in_60_seconds_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (services.PICTURES_AT_ONCE, services.PICTURES_SECONDS) == (8, 60)
    monkeypatch.setattr(services, "PICTURES_SECONDS", 0.3)
    asked: list[str] = []
    end = Event()

    class Hanging:
        def fetch(self, url: str) -> bytes:
            asked.append(url)
            if url.endswith("/k0.png"):
                return picture_bytes()
            end.wait(20)
            raise OSError

    ids = fetched(**{f"k{n}": f"{CDN}/k{n}.png" for n in range(12)})
    try:
        result = save(ids, Hanging())
        assert result.no_picture == 11
        assert len(asked) == 9  # eight wait, the one that came made room; the rest never began
        assert Media.objects.get().entry_id == result.saved[0]
    finally:
        end.set()


def test_each_picture_is_stored_as_it_arrives_and_few_are_held_at_once(drive: Path) -> None:
    lock, asked, held = Lock(), [0], []

    def stored() -> int:
        return len(list(drive.rglob("*.small.age")))  # the last file written of a picture

    class Watching:
        def fetch(self, url: str) -> bytes:
            with lock:
                asked[0] += 1
                held.append(asked[0] - stored())
            if url.endswith("/k1.png"):  # comes only once an earlier one is stored
                waited_until = monotonic() + 10
                while not stored():
                    if monotonic() > waited_until:
                        raise TimeoutError
                    sleep(0.01)
            return picture_bytes()

    ids = fetched(**{f"k{n}": f"{CDN}/k{n}.png" for n in range(20)})
    assert save(ids, Watching()).no_picture == 0
    assert Media.objects.count() == 20
    assert max(held) <= 8


@pytest.mark.usefixtures("drive")
def test_what_arrived_when_the_time_ends_is_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(services, "PICTURES_SECONDS", 0.5)
    end = Event()

    class Late:
        def fetch(self, url: str) -> bytes:
            if url.endswith("/k0.png"):
                end.wait(20)
            return picture_bytes()

    ids = fetched(**{f"k{n}": f"{CDN}/k{n}.png" for n in range(6)})
    try:
        result = save(ids, Late())
        assert (result.no_picture, Media.objects.count()) == (1, 5)
    finally:
        end.set()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("drive")
def test_no_transaction_is_open_while_a_picture_is_loaded() -> None:
    ids = fetched(one=f"{CDN}/a.png")
    main = transaction.get_connection()
    seen: list[bool] = []

    class Looking:
        def fetch(self, url: str) -> bytes:
            seen.append(main.in_atomic_block)
            return picture_bytes()

    assert save(ids, Looking()).no_picture == 0
    assert seen == [False]


# --- the page and the API ----------------------------------------------------------------


@pytest.mark.usefixtures("drive")
def test_the_action_and_the_api_save_the_picture_too(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    pictures = FakePictures({f"{CDN}/a.png": picture_bytes(), f"{CDN}/b.png": OSError()})
    monkeypatch.setattr(adapters, "picture_fetcher", lambda: pictures)
    one, two, three, four = fetched(
        one=f"{CDN}/a.png", two=f"{CDN}/b.png", three=f"{CDN}/a.png", four=f"{CDN}/b.png"
    )
    page = owner.post(
        ITEMS, {"action": "save_selected", "_selected_action": [str(one), str(two)]}, follow=True
    )
    assert "Đã lưu 2 bài. 1 bài không lưu được ảnh." in page.content.decode()
    answered = owner.post(
        SAVE, {"item_ids": [str(three), str(four)]}, content_type="application/json"
    ).json()
    assert (answered["no_picture"], answered["message"]) == (
        1, "Đã lưu 2 bài. 1 bài không lưu được ảnh.",
    )  # fmt: skip
    assert Media.objects.count() == 2
    assert set(Media.objects.values_list("created_at", flat=True)) == {LATER}


def cells(page: Any) -> list[str]:
    return re.findall(r'<td class="field-picture">(.*?)</td>', page.content.decode())


@pytest.mark.usefixtures("drive")
def test_the_saved_list_shows_the_main_image_in_its_first_column(owner: Client) -> None:
    ids = fetched(one=f"{CDN}/a.png", two="")
    (one, _) = save(ids, FakePictures({f"{CDN}/a.png": picture_bytes()})).saved
    media.add_media(one, mode=PUBLIC, files=[upload(data=picture_bytes(color="blue"))])
    main = media_reads.main_image(one, mode=PUBLIC)
    assert main is not None
    page = owner.get(ARTICLES)
    assert page.context["cl"].list_display[1] == "picture"  # after the tick box
    assert sorted(cells(page)) == [
        "", f'<img src="/api/media/{main.pk}/small" width="80" alt="">',
    ]  # fmt: skip
    assert re.search(rf'field-title"><a href="{ARTICLES}{one}/change/', page.content.decode())
    media.trash_media(main.pk, mode=PUBLIC)
    assert cells(owner.get(ARTICLES)) == ["", ""]


@pytest.mark.usefixtures("drive")
def test_the_saved_list_takes_the_same_number_of_queries_however_many_pictures(
    owner: Client,
) -> None:
    pictures = {f"k{n}": f"{CDN}/k{n}.png" for n in range(8)}
    ids = fetched(**pictures)
    loaded = FakePictures(dict.fromkeys(pictures.values(), picture_bytes()))
    counts = []
    for part in (ids[:2], ids[2:]):
        save(part, loaded)
        with CaptureQueriesContext(connection) as queries:
            page = owner.get(ARTICLES)
        counts.append(len(queries))
    assert len([cell for cell in cells(page) if cell]) == 8
    assert counts[0] == counts[1]


@pytest.mark.usefixtures("drive")
def test_the_page_of_a_saved_article_has_the_box_of_pictures(owner: Client) -> None:
    (one,) = save(
        fetched(one=f"{CDN}/a.png"), FakePictures({f"{CDN}/a.png": picture_bytes()})
    ).saved
    (kept,) = media_reads.list_media(one, mode=PUBLIC)
    html = owner.get(f"{ARTICLES}{one}/change/").content.decode()
    assert f'<img src="/api/media/{kept.pk}/small" width="80" alt="">' in html
    add = f"/admin/media/media/add/?entry={one}"
    assert f'<a href="{add}">Thêm ảnh</a>' in html
    sent = {"entry": str(one), "pictures": [upload(data=picture_bytes(color="blue"))]}
    assert owner.post(add, sent)["Location"] == f"{ARTICLES}{one}/change/"
    assert len(media_reads.list_media(one, mode=PUBLIC)) == 2
    assert "Thêm ảnh" not in owner.get(f"{ARTICLES}add/").content.decode()
