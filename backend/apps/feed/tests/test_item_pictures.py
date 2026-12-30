"""Pictures of fetched articles: found in the feed, stored, shown (small-gaps.md → 5. Feeds)."""

import re
from datetime import timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pytest
from django.contrib.staticfiles import finders
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.feed import parsing, services
from apps.feed.adapters import FetchAnswer
from apps.feed.models import Item, Source
from apps.feed.parsing import parse_feed
from apps.feed.tests.factories import ARTICLE_URL, T0, FakeFetcher, rss, rss_item, source
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import FakeClock, make_owner_client, unlock

PUBLIC = PrivacyMode.PUBLIC
ITEMS = "/admin/feed/item/"
CDN = "https://img.example.test"
THUMBNAIL = f'<media:thumbnail url="{CDN}/thumbnail.jpg"/>'
CONTENT = f'<media:content url="{CDN}/content.jpg" medium="image"/>'
ENCLOSURE = f'<enclosure url="{CDN}/enclosure.jpg" type="image/jpeg" length="1"/>'
IN_SUMMARY = f'<img src="{CDN}/summary.jpg">'
IN_CONTENT = f'<img src="{CDN}/text.jpg">'


def item(
    *parts: str, summary: str = "Tóm tắt", content: str = "", link: str = ARTICLE_URL
) -> bytes:  # fmt: skip
    body = f"<content:encoded>{escape(content)}</content:encoded>" if content else ""
    return rss(
        f"<item><title>Bài</title><link>{link}</link>{''.join(parts)}"
        f"<description>{escape(summary)}</description>{body}</item>"
    )


def picture(body: bytes) -> str:
    feed = parse_feed(body, now=T0)
    assert feed is not None
    (parsed,) = feed.items
    return parsed.image_url


# --- where the address comes from --------------------------------------------------------


def test_the_first_of_the_places_that_has_a_picture_is_taken() -> None:
    everything = {
        "thumbnail": THUMBNAIL, "content": CONTENT, "enclosure": ENCLOSURE,
        "summary": IN_SUMMARY, "text": IN_CONTENT,
    }  # fmt: skip
    while everything:
        first = next(iter(everything))
        body = item(
            # written in the opposite order: the kind decides, not the place in the feed
            everything.get("enclosure", ""),
            everything.get("content", ""),
            everything.get("thumbnail", ""),
            summary=everything.get("summary", "Tóm tắt"),
            content=everything.get("text", ""),
        )
        assert picture(body) == f"{CDN}/{first}.jpg"
        del everything[first]
    assert picture(item()) == ""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (item(THUMBNAIL), "thumbnail"),
        (item(CONTENT), "content"),
        (item(ENCLOSURE), "enclosure"),
        (item(summary=IN_SUMMARY), "summary"),
        (item(content=IN_CONTENT), "text"),
    ],
)
def test_each_place_alone_gives_its_picture(body: bytes, expected: str) -> None:
    assert picture(body) == f"{CDN}/{expected}.jpg"


@pytest.mark.parametrize(
    ("attributes", "taken"),
    [
        ('medium="image"', True),
        ('type="image/webp"', True),
        ('type="IMAGE/PNG"', True),
        ("", True),
        ('medium="video"', False),
        ('type="video/mp4"', False),
        ('medium="video" type="video/mp4"', False),
    ],
)
def test_media_content_counts_only_when_it_may_be_a_picture(attributes: str, taken: bool) -> None:
    body = item(f'<media:content url="{CDN}/a" {attributes}/>')
    assert picture(body) == (f"{CDN}/a" if taken else "")


def test_an_enclosure_that_is_no_picture_is_passed_over() -> None:
    sound = f'<enclosure url="{CDN}/talk.mp3" type="audio/mpeg" length="1"/>'
    assert picture(item(sound)) == ""
    assert picture(item(sound, ENCLOSURE)) == f"{CDN}/enclosure.jpg"


def test_an_address_that_is_not_public_leaves_the_turn_to_the_next() -> None:
    local = '<media:thumbnail url="http://192.168.1.1/a.jpg"/>'
    assert picture(item(local, CONTENT)) == f"{CDN}/content.jpg"
    assert picture(item(local)) == ""


@pytest.mark.parametrize(
    ("size", "taken"),
    [
        ('width="1" height="1"', False),
        ('width="49"', False),
        ('height="49"', False),
        ('width="600" height="20"', False),
        ('width="16px"', False),
        ('width=" 16 "', False),
        ('width="1.5"', False),
        ('width="0"', False),
        ('width="50" height="50"', True),
        ('width="100%"', True),
        ('width="40%"', True),
        ('width="auto" height=""', True),
        ("width", True),
    ],
)
def test_an_image_said_to_be_small_is_skipped(size: str, taken: bool) -> None:
    small = f'<img src="{CDN}/pixel.gif" {size}>'
    assert picture(item(summary=f"{small} Tin")) == (f"{CDN}/pixel.gif" if taken else "")
    expected = "pixel.gif" if taken else "summary.jpg"
    assert picture(item(summary=f"{small}{IN_SUMMARY}")) == f"{CDN}/{expected}"


AVATAR = "https://1.gravatar.com/avatar/0123abcd?s=96&amp;d=identicon"
EMOJI = "https://s.w.org/images/core/emoji/16.0.1/72x72/1f600.png"
SMILEY = f'<img src="{CDN}/wp-includes/images/smilies/smile.gif" class="big wp-smiley">'


def test_the_face_of_the_author_and_emoji_are_skipped_in_every_place() -> None:
    for address in (AVATAR, EMOJI, AVATAR.replace("1.gravatar", "gravatar")):
        for skipped in (
            item(f'<media:thumbnail url="{address}"/>', summary=IN_SUMMARY),
            item(f'<media:content url="{address}" medium="image"/>', summary=IN_SUMMARY),
            item(f'<enclosure url="{address}" type="image/png" length="1"/>', summary=IN_SUMMARY),
            item(summary=f'<img src="{address}">{IN_SUMMARY}'),
            item(summary="Tin", content=f'<img src="{address}">{IN_SUMMARY}'),
        ):
            assert picture(skipped) == f"{CDN}/summary.jpg"
        assert picture(item(f'<media:thumbnail url="{address}"/>')) == ""
    assert picture(item(summary=f"{SMILEY}{IN_SUMMARY}")) == f"{CDN}/summary.jpg"
    assert picture(item(summary=SMILEY)) == ""


@pytest.mark.parametrize(
    "url",
    [
        f"{CDN}/avatar/a.jpg",
        "https://notgravatar.com/avatar/a.jpg",
        "https://gravatar.com/blog/a.jpg",
        "https://s.w.org/images/news/a.jpg",
    ],
)
def test_an_address_only_like_those_is_kept(url: str) -> None:
    assert picture(item(f'<media:thumbnail url="{url}"/>')) == url


def test_broken_html_still_gives_its_picture_and_never_fails() -> None:
    assert picture(item(summary=f"<p><b>Tin <a href='x{IN_SUMMARY}</i>")) in {
        "",
        f"{CDN}/summary.jpg",
    }
    assert picture(item(summary=f"</p><b>Tin {IN_SUMMARY}<i><td>")) == f"{CDN}/summary.jpg"
    assert picture(item(summary=f"{IN_SUMMARY}<img src=")) == f"{CDN}/summary.jpg"
    assert picture(item(summary="<img><img alt='x'><img src=''>")) == ""


@pytest.mark.parametrize(
    "odd",
    ["<![foo[ x ]]>", "<![if !mso]>", "<![", "<!x y>", "<!-->", "<?php x", "&#xFFFFFFFFFF;", "</"],
)
def test_markup_that_is_no_html_does_not_fail_the_fetch(odd: str) -> None:
    """Parsed as it is, without what feedparser cleans away before."""
    entry = {"summary": f"{IN_SUMMARY}{odd}", "content": [{"value": None}, {}]}
    assert parsing._image_url(entry, article_url=ARTICLE_URL) == f"{CDN}/summary.jpg"


@pytest.mark.parametrize(
    ("link", "raw", "expected"),
    [
        ("http://www.example.test/post", "//img.example.test/a.jpg", "http://img.example.test/a.jpg"),
        ("https://www.example.test/post", "//img.example.test/a.jpg", f"{CDN}/a.jpg"),
        ("", "//img.example.test/a.jpg", f"{CDN}/a.jpg"),
        (ARTICLE_URL, "/a.jpg", ""),
        (ARTICLE_URL, "a.jpg", ""),
        (ARTICLE_URL, "//127.0.0.1/a.jpg", ""),
    ],
)  # fmt: skip
def test_an_address_without_scheme_takes_that_of_the_article(
    link: str, raw: str, expected: str
) -> None:
    assert picture(item(f'<media:thumbnail url="{raw}"/>', link=link)) == expected
    assert picture(item(summary=f'<img src="{raw}">', link=link)) == expected


def test_an_address_of_2001_characters_is_no_picture() -> None:
    start = f"{CDN}/"
    longest = start + "a" * (2_000 - len(start))
    assert picture(item(f'<media:thumbnail url="{longest}"/>')) == longest
    assert picture(item(f'<media:thumbnail url="{longest}a"/>')) == ""


def test_html_is_searched_only_up_to_its_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parsing.HTML_SEARCHED == 200_000
    monkeypatch.setattr(parsing, "HTML_SEARCHED", 100)
    assert picture(item(summary=IN_SUMMARY)) == f"{CDN}/summary.jpg"
    assert picture(item(summary="a" * 100 + IN_SUMMARY)) == ""


# --- stored, and followed as a headline is -----------------------------------------------


def fetch(feed: Source, *items: str, hours: int = 0) -> None:
    answer = FakeFetcher({feed.url: FetchAnswer(200, rss(*items))})
    services.fetch_sources(
        [feed.pk], mode=PUBLIC, now=T0 + timedelta(hours=hours), fetcher=answer
    )  # fmt: skip


def stored(key: str = "one") -> str:
    return Item.objects.get(key=key).image_url


@pytest.mark.django_db
def test_the_picture_follows_the_feed_and_an_empty_one_keeps_the_old() -> None:
    feed = source()
    fetch(feed, rss_item("one"))
    assert stored() == ""
    fetch(feed, rss_item("one", picture=f"{CDN}/old.jpg"), hours=1)
    assert stored() == f"{CDN}/old.jpg"
    fetch(feed, rss_item("one", picture=f"{CDN}/new.jpg"), hours=2)
    assert stored() == f"{CDN}/new.jpg"
    fetch(feed, rss_item("one"), hours=3)
    assert stored() == f"{CDN}/new.jpg"


@pytest.mark.django_db
def test_the_picture_of_a_saved_article_stays_as_it_was() -> None:
    feed = source()
    fetch(feed, rss_item("one", picture=f"{CDN}/old.jpg"))
    services.save_items([Item.objects.get().pk], mode=PUBLIC, now=T0)
    fetch(feed, rss_item("one", picture=f"{CDN}/new.jpg"), hours=1)
    assert stored() == f"{CDN}/old.jpg"


@pytest.mark.django_db
def test_an_unchanged_picture_writes_nothing() -> None:
    feed = source()
    fetch(feed, rss_item("one", picture=f"{CDN}/a.jpg"))
    with CaptureQueriesContext(connection) as queries:
        fetch(feed, rss_item("one", picture=f"{CDN}/a.jpg"), hours=1)
    assert not [q for q in queries if q["sql"].startswith("UPDATE") and "image_url" in q["sql"]]


@pytest.mark.django_db(transaction=True)
def test_the_picture_address_migrates_back_and_forward_without_touching_the_articles() -> None:
    fetch(source(), rss_item("one", picture=f"{CDN}/a.jpg"), rss_item("two"))
    before = list(Item.objects.order_by("pk").values("pk", "key", "title", "url"))

    def columns() -> set[str]:
        with connection.cursor() as cursor:
            table = connection.introspection.get_table_description(cursor, "feed_item")
        return {column.name for column in table}

    try:
        call_command("migrate", "feed", "0003_item_read_at", verbosity=0)
        assert "image_url" not in columns()
    finally:
        call_command("migrate", "feed", verbosity=0)
    assert "image_url" in columns()
    assert list(Item.objects.order_by("pk").values("pk", "key", "title", "url")) == before
    assert set(Item.objects.values_list("image_url", flat=True)) == {""}


# --- the page and the API ----------------------------------------------------------------


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Client:
    monkeypatch.setattr(vault, "clock", FakeClock(T0))
    return make_owner_client()


def cells(page: Any) -> list[str]:
    return re.findall(r'<td class="field-picture">(.*?)</td>', page.content.decode())


@pytest.mark.django_db
def test_the_list_opens_with_the_picture_loaded_late_and_without_the_apps_address(
    owner: Client,
) -> None:
    fetch(source(), rss_item("one", picture=f"{CDN}/a.jpg?w=1&h=2"))
    page = owner.get(ITEMS)
    assert page.context["cl"].list_display[1] == "picture"  # after the tick box
    assert cells(page) == [
        '<img loading="lazy" referrerpolicy="no-referrer" alt="" width="80" '
        f'src="{CDN}/a.jpg?w=1&amp;h=2">'
    ]


@pytest.mark.django_db
def test_an_article_without_a_picture_has_an_empty_cell(owner: Client) -> None:
    fetch(source(), rss_item("one"))
    assert cells(owner.get(ITEMS)) == [""]


@pytest.mark.django_db
def test_a_quote_in_the_address_cannot_leave_the_attribute(owner: Client) -> None:
    fetch(source(), rss_item("one", picture=f'{CDN}/a.jpg"onload="alert(1)'))
    (cell,) = cells(owner.get(ITEMS))
    assert 'src="https://img.example.test/a.jpg&quot;onload=&quot;alert(1)"' in cell
    assert cell.count('"') == 10  # five attributes, nothing else


@pytest.mark.django_db
def test_a_local_address_already_stored_is_neither_shown_nor_answered(owner: Client) -> None:
    fetch(source(), rss_item("one"))
    Item.objects.update(image_url="http://127.0.0.1:8765/admin/logout/")
    assert cells(owner.get(ITEMS)) == [""]
    assert owner.get("/api/feed/items").json()["items"][0]["image_url"] == ""


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stored_url", "asked"),
    [
        ("http://img.example.test/a.jpg", f"{CDN}/a.jpg"),
        ("HTTP://img.example.test/http://a.jpg", f"{CDN}/http://a.jpg"),
        (f"{CDN}:8443/a.jpg", f"{CDN}:8443/a.jpg"),
        ("http://img.example.test:8080/a.jpg", None),
        ("http://img.example.test:80/a.jpg", None),
    ],
)
def test_the_list_asks_for_pictures_only_over_https(
    owner: Client, stored_url: str, asked: str | None
) -> None:
    fetch(source(), rss_item("one", picture=stored_url))
    (cell,) = cells(owner.get(ITEMS))
    assert re.findall(r'src="([^"]*)"', cell) == ([asked] if asked else [])
    assert stored() == stored_url  # only the page changes it
    assert owner.get("/api/feed/items").json()["items"][0]["image_url"] == stored_url


GUARDS = {
    "Content-Security-Policy": "img-src 'self' data: https:",
    "Cross-Origin-Embedder-Policy": "credentialless",
}


@pytest.mark.django_db
def test_the_list_keeps_its_pictures_off_the_local_network_and_sends_no_cookies(
    owner: Client,
) -> None:
    fetch(source(), rss_item("one", picture=f"{CDN}/a.jpg"))
    drawn = [
        owner.get(ITEMS),
        owner.get(ITEMS, {"da-doc": "tat-ca", "p": "9"}),
        owner.post(ITEMS, {"_feed_search": "1", "search": "Bài"}, follow=True),
        owner.post(ITEMS, {"action": "mark_read"}, follow=True),
        owner.post(ITEMS, {}),
    ]
    unlock(owner)
    drawn.append(owner.get(ITEMS))
    for page in drawn:
        assert page.status_code == 200
        assert 'id="changelist"' in page.content.decode()
        assert {name: page.headers.get(name) for name in GUARDS} == GUARDS


@pytest.mark.django_db
def test_other_pages_have_no_such_headers(owner: Client) -> None:
    fetch(source(), rss_item("one"))
    one = Item.objects.get().pk
    for address in (
        "/admin/", "/admin/feed/source/", "/admin/feed/article/", f"{ITEMS}{one}/change/",
        "/admin/media/media/", "/api/feed/items",
    ):  # fmt: skip
        page = owner.get(address)
        assert page.status_code == 200
        assert not [name for name in GUARDS if page.has_header(name)]


@pytest.mark.django_db
def test_the_api_answers_the_picture_address(owner: Client) -> None:
    fetch(source(), rss_item("one", picture=f"{CDN}/a.jpg"))
    assert owner.get("/api/feed/items").json()["items"][0]["image_url"] == f"{CDN}/a.jpg"


@pytest.mark.django_db
def test_the_list_takes_the_same_number_of_queries_however_many_pictures(owner: Client) -> None:
    feed, counts = source(), []
    for size in (2, 20):
        fetch(feed, *(rss_item(str(n), picture=f"{CDN}/{n}.jpg") for n in range(size)))
        with CaptureQueriesContext(connection) as queries:
            assert len(cells(owner.get(ITEMS))) == size
        counts.append(len(queries))
    assert counts[0] == counts[1]


def test_a_picture_that_does_not_load_is_hidden_by_the_script_of_the_page() -> None:
    path = finders.find("feed/read.js")
    assert isinstance(path, str)
    script = Path(path).read_text(encoding="utf-8")
    # `error` does not bubble: without `true` the page would never hear of it.
    assert re.search(
        r'addEventListener\(\s*"error",.*?\.field-picture img.*?hidden = true;.*?\},\s*true,',
        script, re.DOTALL,
    )  # fmt: skip
