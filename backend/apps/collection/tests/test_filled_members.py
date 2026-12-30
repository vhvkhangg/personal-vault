"""What a collection that fills itself holds, counts and exports
(docs/modules/small-gaps.md → 3. Collections)."""

from collections.abc import Callable
from datetime import timedelta
from itertools import product

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.collection import selectors, services
from apps.collection.selectors import HeldIn, collections_holding
from apps.collection.tests.factories import PRIVATE, PUBLIC, T0, make_collection, make_filled
from apps.fiction import services as fiction
from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.finance.tests.factories import make_wallet
from apps.knowledge.tests.factories import make_note
from apps.location.tests.factories import make_place
from apps.vault import services as vault
from apps.vault.models import Entry, ProgressStatus, SyncChange, Tag
from apps.vault.selectors import EntryNotFound
from apps.vault.services import WorkData
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

MARKS = (False, True)
FICTION, FILM, PLACE = "fiction.fiction", "film.film", "location.place"
pytestmark = pytest.mark.django_db


def _tag(name: str) -> Tag:
    return Tag.objects.get(name=name)


def _give(entry: Entry, *tags: str, rating: int | None = None, favorite: bool = False) -> Entry:
    for name in tags:
        vault.tag_entry(entry.pk, _tag(name).pk, mode=PRIVATE, now=T0)
    vault.set_rating(entry.pk, mode=PRIVATE, rating=rating, now=T0)
    vault.set_favorite(entry.pk, mode=PRIVATE, favorite=favorite, now=T0)
    return entry


def _names(rule: dict[str, object], *, mode: PrivacyMode = PUBLIC) -> list[str]:
    row = make_filled(rule)
    items = selectors.list_items(row.pk, mode=mode)
    assert [item.rank for item in items] == list(range(1, len(items) + 1))
    assert {(item.id, item.note) for item in items} <= {(None, "")}
    assert selectors.count_items(row, mode=mode) == len(items)
    return [item.entry.name for item in items]


# --- each condition ---------------------------------------------------------------------


def test_kinds() -> None:
    make_fiction("Truyện")
    make_film("Phim")
    make_note("Ghi chú")
    assert _names({"kinds": [FICTION]}) == ["Truyện"]
    assert _names({"kinds": [FICTION, FILM]}) == ["Phim", "Truyện"]
    assert _names({"kinds": [PLACE]}) == []


def test_no_kind_ticked_takes_any_kind_but_collections() -> None:
    makers: tuple[Callable[[str], Entry], ...] = (
        make_fiction, make_film, make_note, make_wallet, make_place, make_collection,
    )  # fmt: skip
    made = [_give(make(f"Mục {number}"), favorite=True) for number, make in enumerate(makers)]
    itself = make_filled({"favorite": True})
    vault.set_favorite(itself.pk, mode=PUBLIC, favorite=True, now=T0)
    items = selectors.list_items(itself.pk, mode=PUBLIC)
    assert [item.entry.id for item in items] == [entry.pk for entry in made[:-1]]


def test_every_wanted_tag() -> None:
    _give(make_fiction("Cả hai"), "HE", "Cổ Trang")
    _give(make_fiction("Một"), "HE")
    make_fiction("Không")
    he, old = str(_tag("HE").pk), str(_tag("Cổ Trang").pk)
    assert _names({"tags": [he]}) == ["Cả hai", "Một"]
    assert _names({"tags": [he, old]}) == ["Cả hai"]


def test_none_of_the_unwanted_tags() -> None:
    _give(make_fiction("Cả hai"), "HE", "Cổ Trang")
    _give(make_fiction("Một"), "HE")
    make_fiction("Không")
    he, old = str(_tag("HE").pk), str(_tag("Cổ Trang").pk)
    assert _names({"without_tags": [old]}) == ["Không", "Một"]
    assert _names({"without_tags": [he, old]}) == ["Không"]
    assert _names({"tags": [he], "without_tags": [old]}) == ["Một"]


def test_rating_from() -> None:
    for rating in (7, 8, 9, None):
        _give(make_fiction(f"Truyện {rating}"), rating=rating)
    make_note("Ghi chú")  # never rated
    assert _names({"rating_from": 8}) == ["Truyện 8", "Truyện 9"]
    assert _names({"rating_from": 1}) == ["Truyện 7", "Truyện 8", "Truyện 9"]


def test_favorite() -> None:
    _give(make_fiction("Có sao"), favorite=True)
    make_fiction("Không sao")
    assert _names({"favorite": True}) == ["Có sao"]


def test_statuses_of_every_kind_that_has_one() -> None:
    make_fiction("Truyện đọc xong", work=WorkData(status=ProgressStatus.DONE))
    make_fiction("Truyện bỏ dở", work=WorkData(status=ProgressStatus.DROPPED))
    make_fiction("Truyện không rõ")
    make_film("Phim xem xong", work=WorkData(status=ProgressStatus.DONE))
    make_place("Quán đã đến", status="visited")
    make_place("Quán muốn đến", status="want")
    make_note("Ghi chú")
    assert _names({"statuses": ["done"]}) == ["Phim xem xong", "Truyện đọc xong"]
    assert _names({"statuses": ["done", "visited"]}) == [
        "Phim xem xong", "Quán đã đến", "Truyện đọc xong",
    ]  # fmt: skip
    assert _names({"statuses": ["done"], "kinds": [FICTION]}) == ["Truyện đọc xong"]
    assert _names({"statuses": ["visited"], "kinds": [FICTION]}) == []


def test_all_conditions_together() -> None:
    done = WorkData(status=ProgressStatus.DONE)
    _give(make_fiction("Đủ", work=done), "HE", rating=9, favorite=True)
    _give(make_fiction("Thiếu tag", work=done), rating=9, favorite=True)
    _give(make_fiction("Thiếu điểm", work=done), "HE", rating=7, favorite=True)
    _give(make_fiction("Thiếu sao", work=done), "HE", rating=9)
    _give(make_fiction("Thiếu trạng thái"), "HE", rating=9, favorite=True)
    _give(make_film("Khác loại", work=done), "HE", rating=9, favorite=True)
    assert _names(
        {"kinds": [FICTION], "tags": [str(_tag("HE").pk)], "rating_from": 8, "favorite": True,
         "statuses": ["done"]}
    ) == ["Đủ"]  # fmt: skip


# --- order ------------------------------------------------------------------------------


def test_the_three_orders_with_ties() -> None:
    for name, rating, day in (
        ("Đọc", 8, 2), ("Ăn", 8, 0), ("Bánh", None, 1), ("An", None, 1), ("Cá", 10, 0),
    ):  # fmt: skip
        _give(make_fiction(name, at=T0 + timedelta(days=day)), rating=rating)
    rule: dict[str, object] = {"kinds": [FICTION]}
    assert _names(rule) == ["An", "Ăn", "Bánh", "Cá", "Đọc"]
    assert _names({**rule, "order": "rating"}) == ["Cá", "Ăn", "Đọc", "An", "Bánh"]
    assert _names({**rule, "order": "newest"}) == ["Đọc", "An", "Bánh", "Ăn", "Cá"]


@pytest.mark.parametrize("order", ["name", "rating", "newest"])
def test_equal_names_come_by_id(order: str) -> None:
    made = sorted(make_fiction("Trùng tên").pk for _ in range(5))
    row = make_filled({"kinds": [FICTION], "order": order})
    assert [item.entry.id for item in selectors.list_items(row.pk, mode=PUBLIC)] == made


# --- it follows the entries -------------------------------------------------------------


def test_it_follows_the_entries_without_a_write_of_its_own() -> None:
    he = _tag("HE").pk
    row = make_filled({"tags": [str(he)], "rating_from": 8, "statuses": ["done"]})
    entries_before = SyncChange.objects.filter(entity_id=row.pk).count()

    def held() -> bool:
        items = [item.entry.id for item in selectors.list_items(row.pk, mode=PUBLIC)]
        assert items in ([], [story.pk])
        assert selectors.count_items(row, mode=PUBLIC) == len(items)
        return bool(items)

    def status(value: ProgressStatus) -> None:
        fiction.update_fiction(story.pk, mode=PUBLIC, now=T0, changes={"status": value})

    story = make_fiction("Truyện ngày mai", work=WorkData(status=ProgressStatus.DONE))
    _give(story, "HE", rating=9)
    assert held()
    out_and_in: tuple[tuple[Callable[[], object], Callable[[], object]], ...] = (
        (
            lambda: vault.untag_entry(story.pk, he, mode=PUBLIC, now=T0),
            lambda: vault.tag_entry(story.pk, he, mode=PUBLIC, now=T0),
        ),
        (
            lambda: vault.set_rating(story.pk, mode=PUBLIC, rating=7, now=T0),
            lambda: vault.set_rating(story.pk, mode=PUBLIC, rating=8, now=T0),
        ),
        (lambda: status(ProgressStatus.DROPPED), lambda: status(ProgressStatus.DONE)),
        (
            lambda: vault.trash_entry(story.pk, mode=PUBLIC, now=T0),
            lambda: vault.restore_entry(story.pk, mode=PUBLIC, now=T0),
        ),
    )
    for leave, come_back in out_and_in:
        leave()
        assert not held()
        come_back()
        assert held()
    assert SyncChange.objects.filter(entity_id=row.pk).count() == entries_before
    assert not SyncChange.objects.filter(entity="collection.collectionitem").exists()


# --- marks and the trash: every combination ---------------------------------------------


@pytest.mark.parametrize(
    ("row_nsfw", "entry_nsfw", "mode", "trashed"),
    list(product(MARKS, MARKS, (PUBLIC, PRIVATE), ("", "entry", "collection"))),
)
def test_it_holds_only_live_entries_of_its_own_mark_this_mode_sees(
    row_nsfw: bool, entry_nsfw: bool, mode: PrivacyMode, trashed: str
) -> None:
    entry = make_fiction("Truyện CANARY-PRIVATE" if entry_nsfw else "Truyện", nsfw=entry_nsfw)
    row = make_filled(
        {"kinds": [FICTION]}, "Bộ CANARY-PRIVATE" if row_nsfw else "Bộ thử", nsfw=row_nsfw
    )
    if trashed:
        gone = entry if trashed == "entry" else row
        vault.trash_entry(gone.pk, mode=PRIVATE, now=T0)
    client = make_owner_client()
    if mode is PRIVATE:
        unlock(client)
    api = "/api/nsfw" if mode is PRIVATE else "/api"
    items = client.get(f"{api}/collections/{row.pk}/items")
    one = client.get(f"{api}/collections/{row.pk}")

    listed = {found.pk: found for found in selectors.list_collections(mode=mode)}
    row_visible = trashed != "collection" and (mode is PRIVATE or not row_nsfw)
    entry_visible = trashed != "entry" and (mode is PRIVATE or not entry_nsfw)
    assert set(listed) == ({row.pk} if row_visible else set())
    if row_visible:
        fits = entry_visible and row_nsfw == entry_nsfw
        shown = [entry.pk] * fits
        assert [i.entry.id for i in selectors.list_items(row.pk, mode=mode)] == shown
        assert selectors.count_items(listed[row.pk], mode=mode) == len(shown)
        assert [found["entry"]["id"] for found in items.json()] == [str(pk) for pk in shown]
        assert one.json()["item_count"] == len(shown)
    else:
        fits = False
        with pytest.raises(EntryNotFound):
            selectors.list_items(row.pk, mode=mode)
        assert (items.status_code, one.status_code) == (404, 404)
    if entry_visible:
        assert [held.id for held in collections_holding(entry.pk, mode=mode)] == [row.pk] * fits
    else:
        with pytest.raises(EntryNotFound):
            collections_holding(entry.pk, mode=mode)


def test_its_mark_changes_at_any_time() -> None:
    normal = make_fiction("Truyện")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    row = make_filled({"kinds": [FICTION]})
    for nsfw, held in ((True, hidden), (False, normal)):
        vault.set_nsfw(row.pk, mode=PRIVATE, nsfw=nsfw, now=T0)
        assert [i.entry.id for i in selectors.list_items(row.pk, mode=PRIVATE)] == [held.pk]


# --- "Nằm trong bộ sưu tập" -------------------------------------------------------------


def test_an_entry_names_the_self_filling_collections_beside_the_others() -> None:
    story = make_fiction()
    by_hand = make_collection("Top truyện cổ trang")
    services.add_item(by_hand.pk, mode=PUBLIC, entry_id=story.pk)
    filled = make_filled({"kinds": [FICTION]}, "Truyện HE hay")
    make_filled({"kinds": [FILM]}, "Phim")
    assert collections_holding(story.pk, mode=PUBLIC) == [
        HeldIn(by_hand.pk, "Top truyện cổ trang", filled=False),
        HeldIn(filled.pk, "Truyện HE hay", filled=True),
    ]
    page = make_owner_client().get(f"/admin/fiction/fiction/{story.pk}/change/")
    link = '<a href="/admin/collection/collection/{}/change/">{}</a>'
    assert (
        f"{link.format(by_hand.pk, 'Top truyện cổ trang')} · "
        f"{link.format(filled.pk, 'Truyện HE hay')} (tự đầy)"
    ) in page.content.decode()


# --- counts -----------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["/api/collections?limit=100", "/admin/collection/collection/"])
def test_the_list_asks_at_most_one_query_more_for_each(where: str) -> None:
    story = _give(make_fiction(), "HE", rating=9)
    services.add_item(make_collection("Bằng tay").pk, mode=PUBLIC, entry_id=story.pk)
    client = make_owner_client()

    def queries() -> int:
        with CaptureQueriesContext(connection) as asked:
            assert client.get(where).status_code == 200
        return len(asked)

    queries()  # the first request also fills caches
    before = queries()
    rule: dict[str, object] = {
        "kinds": [FICTION], "tags": [str(_tag("HE").pk)],
        "without_tags": [str(_tag("Cổ Trang").pk)], "rating_from": 8,
    }  # fmt: skip
    for number in range(30):
        make_filled(rule, f"Tự đầy {number}")
    assert queries() <= before + 30


def test_only_the_rows_of_the_page_shown_are_counted() -> None:
    for number in range(6):
        make_filled({"kinds": [FICTION]}, f"Tự đầy {number}")
    client = make_owner_client()
    client.get("/api/collections?limit=1")
    asked = []
    for limit in (1, 3):
        with CaptureQueriesContext(connection) as queries:
            page = client.get(f"/api/collections?limit={limit}").json()
        assert (page["count"], len(page["items"])) == (6, limit)
        asked.append(len(queries))
    assert asked[1] - asked[0] == 2


def test_the_admin_list_counts_the_items() -> None:
    make_fiction("Một")
    make_fiction("Hai")
    make_filled({"kinds": [FICTION]})
    html = make_owner_client().get("/admin/collection/collection/").content.decode()
    assert '<td class="field-item_count">2</td>' in html


# --- export -----------------------------------------------------------------------------


def test_the_export_says_the_conditions_and_the_members() -> None:
    story = _give(make_fiction("Truyện A"), "HE", rating=8)
    services.add_item(make_collection("Bằng tay").pk, mode=PUBLIC, entry_id=story.pk)
    make_filled({"kinds": [FICTION], "tags": [str(_tag("HE").pk)], "rating_from": 8})
    text = make_owner_client().get("/api/export/collections").content.decode()
    rows = {
        cells[0]: cells
        for line in text.splitlines()
        if line.startswith("| ")
        for cells in [[cell.strip() for cell in line.strip("|").split("|")]]
    }
    assert rows["Tên"] == [
        "Tên", "Tên khác", "Tag", "Yêu thích", "Cập nhật", "Điều kiện", "Số mục", "Các mục",
        "Mô tả",
    ]  # fmt: skip
    assert rows["Bộ tự đầy"][5:8] == ["Truyện · HE · từ 8 điểm", "1", "1. Truyện A (Truyện)"]
    assert rows["Bằng tay"][5:8] == ["", "1", "1. Truyện A (Truyện)"]
