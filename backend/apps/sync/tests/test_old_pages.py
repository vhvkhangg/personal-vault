"""The pages "Xem bản cũ" (docs/modules/sync.md → Looking into a backup (S9a)). The backup's file is
a real one; a fake reader answers with this database as it was when the backup was made. The child
process: `test_open_backup_process`; what counts as different: `test_old_versions`."""

from __future__ import annotations

import html
import json
import logging
import re
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from shutil import rmtree
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from django.contrib.sessions.models import Session
from django.core.signals import got_request_exception
from django.db import DatabaseError, connection
from django.http import HttpRequest
from django.test import Client
from django.views.debug import ExceptionReporter
from pytest_django.fixtures import Settings

from apps.collection.services import add_item, update_item
from apps.collection.tests.factories import make_collection
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.tests.factories import make_film
from apps.people import services as people
from apps.people.models import CreditRole
from apps.people.tests.factories import make_person
from apps.sync import adapters, records, services
from apps.sync.models import Machine
from apps.sync.services.open_backup import LastOpened
from apps.sync.tests.fakes import FakeKeys, make_unreadable
from apps.sync.tests.laptop import NOW, SECRET, forget
from apps.sync.tests.test_open_backup import (
    ANOTHERS,
    CLEARED,
    DAMAGED,
    FOLDER,
    MODULE,
    NEWER,
    NOT_ON,
    NOT_OPENED,
    NOT_READ,
    OPENING,
    FakeReader,
)
from apps.users import selectors as user_selectors
from apps.users import services as user_services
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry
from shared.plain_json import encode
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db

PRIVATE = PrivacyMode.PRIVATE
CANARY = "CANARY-PRIVATE"
LATER = T0 + timedelta(days=1)
AT, STAMP = datetime(2026, 12, 20, 1, 15, 32, tzinfo=UTC), "20261220-081532"  # Vietnam's time
SYNC = "/admin/sync/machine/"
OLD = f"{SYNC}old/"
LIST = f"{OLD}{STAMP}/"
PIN_PAGE = "/privacy/unlock/"

INTRO = (
    "Chọn một bản sao lưu để xem dữ liệu khi đó khác bây giờ ở đâu. "
    "Mở một bản sao lưu mất vài giây."
)
INTRO_OF_MEO = (
    "Chọn một bản sao lưu để so “Mèo” khi đó với bây giờ. Mở một bản sao lưu mất vài giây."
)
NO_BACKUP = "Máy này chưa có bản sao lưu nào. Bấm “Sao lưu ngay” ở trang Đồng bộ."
NOTHING_DIFFERS = "Không có gì khác: mọi thứ khi đó vẫn còn nguyên."
NOTHING_FOUND = "Không có mục nào tên như vậy trong các mục đã mất hoặc đã đổi."
ONLY_TO_LOOK_GONE = (
    "Mục đã mất thì chỉ xem được. Muốn dùng lại nội dung cũ, hãy chép nó vào một mục mới."
)
WAS_NSFW = "Khi đó mục này là NSFW, bây giờ thì không. Đánh dấu NSFW cho nó trước rồi hãy lấy lại."
WAS_NSFW_GONE = "Khi đó mục này là NSFW: nhớ đánh dấu NSFW cho mục mới."


class Desktop:
    """This machine, "desktop": it makes a backup and gives what the child would answer for it."""

    def __init__(self, folder: Path, reader: FakeReader) -> None:
        self.folder = folder
        self.reader = reader

    def back_up(self, at: datetime = AT) -> None:
        services.backup_now(now=at)
        self.answer([[*key, record] for *key, record in records.every_record()])

    def answer(self, found: list[Any]) -> None:
        machine = Machine.objects.get()
        whole = {"machine": [machine.name, str(machine.machine_id)], "records": found}
        self.reader.answer = json.dumps(whole, default=encode).encode()

    @property
    def file(self) -> Path:
        return self.folder / "PV-Backup" / f"desktop-{STAMP}.bak.age"


@pytest.fixture(autouse=True)
def last_opened(monkeypatch: pytest.MonkeyPatch) -> LastOpened:
    fresh = LastOpened(waits_for=timedelta(seconds=0.05))
    monkeypatch.setattr(MODULE, "last_opened", fresh)
    return fresh


@pytest.fixture
def desktop(keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch) -> Desktop:
    reader = FakeReader()
    monkeypatch.setattr(adapters, "backup_reader", reader)
    keys.set(SECRET)
    services.turn_on(name="desktop", now=NOW)
    return Desktop(google, reader)


@pytest.fixture
def owner() -> Client:
    """With the PIN."""
    client = make_owner_client()
    unlock(client)
    return client


def _body(client: Client, url: str, form: dict[str, str] | None = None) -> str:
    response = client.get(url) if form is None else client.post(url, form)
    assert response.status_code == 200, url
    return response.content.decode()


def _words(body: str) -> str:
    """What a reader sees of the page's own part, on one line."""
    [main] = re.findall(r'<main id="content-start".*?</main>', body, re.DOTALL)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", main)).split())


def _links(body: str) -> dict[str, str]:
    """The address behind each link, by its text (the last of those with one text)."""
    found = re.findall(r'<a [^>]*?href="([^"]*)"[^>]*>(.*?)</a>', body, re.DOTALL)
    return {" ".join(text.split()): html.unescape(address) for address, text in found}


def _record(entity_id: UUID, entity: str = ENTRY_ENTITY) -> str:
    return f"{LIST}{entity}/{entity_id}/"


def _review(entry: Entry, text: str) -> None:
    update_fiction(entry.pk, mode=PRIVATE, now=LATER, changes={"review": text})


def _purge(entry: Entry) -> None:
    vault.trash_entry(entry.pk, mode=PRIVATE, now=LATER)
    vault.purge_entry(entry.pk, mode=PRIVATE)


# --- the way in --------------------------------------------------------------------------------


@pytest.mark.parametrize("with_pin", [True, False])
def test_the_sync_page_and_the_page_of_an_entry_lead_to_the_backups(
    desktop: Desktop, with_pin: bool
) -> None:
    story, person = make_fiction("Mèo"), make_person("Người")
    client = make_owner_client()
    if with_pin:
        unlock(client)
    links = list(_links(_body(client, SYNC)))
    assert links.index("Xem bản cũ") == links.index("Khôi phục từ bản sao lưu") + 1
    assert _links(_body(client, SYNC))["Xem bản cũ"] == OLD
    for page, entry in (("fiction/fiction", story), ("people/person", person)):
        links_of_page = _links(_body(client, f"/admin/{page}/{entry.pk}/change/"))
        assert links_of_page["Bản cũ"] == f"{OLD}entry/{entry.pk}/"
    for page in ("fiction/fiction/add/", f"vault/tag/{_tag()}/change/"):  # no entry of its own
        assert "Bản cũ" not in _links(_body(client, f"/admin/{page}"))


def _tag() -> UUID:
    group = vault.create_group(mode=PRIVATE, name=f"Nhóm {uuid4()}")
    return vault.create_tag(group.pk, mode=PRIVATE, name="Tag").pk


@pytest.mark.usefixtures("keys", "google")
def test_before_sync_is_on_the_sync_page_has_the_link_too(owner: Client) -> None:
    assert _links(_body(owner, SYNC))["Xem bản cũ"] == OLD
    words = _words(_body(owner, OLD))
    assert NOT_ON in words
    assert NO_BACKUP not in words


# --- "Bản cũ": the backups -----------------------------------------------------------------------


def test_the_backups_newest_first_each_by_its_time(desktop: Desktop, owner: Client) -> None:
    desktop.back_up()
    services.backup_now(now=AT + timedelta(days=1))
    body = _body(owner, OLD)
    assert INTRO in _words(body)
    times = {text: address for text, address in _links(body).items() if text.endswith("08:15")}
    assert list(times.items()) == [
        ("21/12/2026 08:15", f"{OLD}20261221-081532/"),
        ("20/12/2026 08:15", LIST),
    ]
    assert desktop.reader.given == []  # only their names were read


def test_from_an_entry_each_time_leads_to_its_comparison(desktop: Desktop, owner: Client) -> None:
    story = make_fiction("Mèo")
    desktop.back_up()
    body = _body(owner, f"{OLD}entry/{story.pk}/")
    assert INTRO_OF_MEO in _words(body)
    assert _links(body)["20/12/2026 08:15"] == _record(story.pk)


def test_an_entry_in_the_trash_has_its_backups_too_and_an_unknown_one_none(
    desktop: Desktop, owner: Client
) -> None:
    story = make_fiction("Mèo")
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    desktop.back_up()
    assert INTRO_OF_MEO in _words(_body(owner, f"{OLD}entry/{story.pk}/"))
    assert owner.get(f"{OLD}entry/{uuid4()}/").status_code == 404


def test_no_backup_yet(desktop: Desktop, owner: Client) -> None:
    words = _words(_body(owner, OLD))
    assert NO_BACKUP in words
    assert INTRO not in words


def test_a_folder_that_cannot_be_read(desktop: Desktop, owner: Client) -> None:
    rmtree(desktop.folder)
    words = _words(_body(owner, OLD))
    assert FOLDER in words
    assert NO_BACKUP not in words


# --- the list for one backup -------------------------------------------------------------------


def _three_states(desktop: Desktop) -> dict[str, Entry]:
    """One gone, two in the trash, three changed and one as it was."""
    names = ("Mất", "Rác 1", "Rác 2", "Đổi 1", "Đổi 2", "Đổi 3", "Yên")
    found: dict[str, Entry] = {name: make_fiction(name) for name in names}
    desktop.back_up()
    for name, entry in found.items():
        if name == "Mất":
            _purge(entry)
        elif name.startswith("Rác"):
            vault.trash_entry(entry.pk, mode=PRIVATE, now=LATER)
        elif name.startswith("Đổi"):
            _review(entry, "Mới")
    return found


def test_the_list_says_how_many_and_shows_each_with_its_state(
    desktop: Desktop, owner: Client
) -> None:
    found = _three_states(desktop)
    make_fiction("Thêm sau")
    body = _body(owner, LIST)
    words = _words(body)
    assert (
        "So với lúc 20/12/2026 08:15: 1 mục đã mất, 2 mục trong thùng rác, 3 mục đã đổi. "
        "Mục thêm sau lúc đó không nằm ở đây."
    ) in words
    assert (
        "Tình trạng Loại Tên Xem Đã mất Truyện Mất Xem "
        "Trong thùng rác Truyện Rác 1 Xem Trong thùng rác Truyện Rác 2 Xem "
        "Đã đổi Truyện Đổi 1 Xem Đã đổi Truyện Đổi 2 Xem Đã đổi Truyện Đổi 3 Xem Trang 1/1"
    ) in words
    assert "Yên" not in words
    assert "Thêm sau" not in words
    addresses = re.findall(r'<a href="([^"]*)" target="_blank"[^>]*>Xem</a>', body)
    assert addresses == [_record(entry.pk) for name, entry in found.items() if name != "Yên"]


def test_nothing_differs(desktop: Desktop, owner: Client) -> None:
    make_fiction("Mèo")
    desktop.back_up()
    body = _body(owner, LIST)
    assert NOTHING_DIFFERS in _words(body)
    assert "20/12/2026 08:15" in _words(body)
    assert 'name="q"' not in body  # nothing to search in


def test_the_search_goes_in_the_body_and_can_be_taken_off(desktop: Desktop, owner: Client) -> None:
    _three_states(desktop)
    body = _body(owner, LIST)
    [field] = re.findall(r'<input type="text" name="q"[^>]*>', body)
    assert 'autocomplete="off"' in field
    assert 'placeholder="ví dụ: Mèo"' in field
    assert "Tìm theo tên" in _words(body)
    assert 'type="submit" value="Tìm"' in body
    assert "Bỏ tìm" not in _links(body)

    found = _body(owner, LIST, {"q": " mẤt "})
    assert "Đã mất Truyện Mất Xem Trang 1/1" in _words(found)
    assert "1 mục đã mất, 2 mục trong thùng rác, 3 mục đã đổi." in _words(found)
    assert re.search(r'<input type="text" name="q"[^>]* value="mẤt"', found)
    assert _links(found)["Bỏ tìm"] == LIST

    none = _words(_body(owner, LIST, {"q": "Chó"}))
    assert NOTHING_FOUND in none
    assert NOTHING_DIFFERS not in none
    assert len(desktop.reader.given) == 1  # opened once, for the list and both searches


def _many_gone(desktop: Desktop, *names: str) -> None:
    """A backup with a group of tags of each name, none of them here."""
    group = vault.create_group(mode=PRIVATE, name="Nhóm")
    [found] = [
        record
        for entity, pk, record in records.every_record()
        if (entity, pk) == ("vault.taggroup", group.pk)
    ]
    text = json.dumps(found, default=encode, ensure_ascii=False)
    desktop.back_up()
    desktop.answer(
        [["vault.taggroup", str(uuid4()), json.loads(text.replace("Nhóm", name))] for name in names]
    )


def _numbered(name: str, how_many: int) -> list[str]:
    return [f"{name} {number:03}" for number in range(1, how_many + 1)]


def _buttons(body: str) -> dict[str, str]:
    """The page each paging button asks for."""
    found = re.findall(r'<button [^>]*name="page" value="(\d+)"[^>]*>(.*?)</button>', body)
    return {text: number for number, text in found}


def test_fifty_a_page_with_buttons_that_keep_the_search(desktop: Desktop, owner: Client) -> None:
    _many_gone(desktop, *_numbered("Khác", 60), *_numbered("Nhóm", 101))
    first = _body(owner, LIST)
    assert first.count(">Xem</a>") == 50
    assert "Trang 1/4" in _words(first)
    assert _buttons(first) == {"Trang sau": "2"}
    assert _paging_form(first)["q"] == ""
    second = _body(owner, LIST, {"q": "nhóm", "page": "2"})
    assert "Trang 2/3" in _words(second)  # of the search, not of the whole list
    shown = re.findall(r"<td>((?:Nhóm|Khác) \d+)</td>", second)
    assert shown == _numbered("Nhóm", 100)[50:]
    assert _buttons(second) == {"Trang trước": "1", "Trang sau": "3"}
    # A form of its own: a word typed above and not searched yet stays out of it.
    assert _paging_form(second)["q"] == "nhóm"
    last = _body(owner, LIST, {**_paging_form(second), "page": "3"})
    assert last.count(">Xem</a>") == 1
    assert "Nhóm 101" in last
    assert _buttons(last) == {"Trang trước": "2"}


def _paging_form(body: str) -> dict[str, str]:
    """What the form around the paging buttons sends, but for the button."""
    forms = re.findall(r"<form ([^>]*)>(.*?)</form>", body, re.DOTALL)
    [(head, inside)] = [found for found in forms if 'name="page"' in found[1]]
    assert 'method="post"' in head
    assert f'action="{LIST}"' in head
    assert "form=" not in inside
    [search] = re.findall(r'<input type="hidden" name="q" value="([^"]*)">', inside)
    return {"q": html.unescape(search)}


def test_after_a_post_the_way_back_from_the_pin_page_is_kept(
    desktop: Desktop, owner: Client
) -> None:
    """The address answers a GET too, and holds no searched word."""
    _three_states(desktop)
    guard = 'var pinPage = "/privacy/unlock/" + "?next=" + encodeURIComponent('
    for form in ({"q": CANARY}, {"q": "", "page": "2"}):
        assert guard in _body(owner, LIST, form)
    failed = _body(owner, f"{OLD}20200101-000000/", {"q": CANARY})
    assert CLEARED in _words(failed)
    assert guard in failed


@pytest.mark.parametrize(("page", "shown"), [("99", "Trang 2/2"), ("x", "Trang 1/2")])
def test_a_page_that_is_not_there(desktop: Desktop, owner: Client, page: str, shown: str) -> None:
    _many_gone(desktop, *_numbered("Nhóm", 51))
    assert shown in _words(_body(owner, LIST, {"page": page}))


# --- one record --------------------------------------------------------------------------------


def test_a_changed_record_side_by_side(desktop: Desktop, owner: Client) -> None:
    story = make_fiction("Mèo")
    _review(story, "Dòng một\n  Dòng <b>hai</b>")
    desktop.back_up()
    _review(story, "Mới")
    body = _body(owner, _record(story.pk))
    words = _words(body)
    assert "Truyện: Mèo" in words
    assert "Các dòng tô màu là chỗ khác nhau." in words
    assert "Trường Lúc 20/12/2026 08:15 Bây giờ" in words
    assert "chỉ để xem" not in words
    # Line breaks as they are, in a cell that keeps them; the older one stands first.
    assert "Dòng một\n  Dòng &lt;b&gt;hai&lt;/b&gt;</label></td><td><label>" in body
    assert "> Mới</label></td>" in body
    assert re.search(r"white-space:\s*pre-wrap", body)
    [marked] = re.findall(r'<tr class="differs"[^>]*>(.*?)</tr>', body, re.DOTALL)
    assert _plain(marked).startswith("Nhận xét (khác) Dòng một")  # not by colour alone
    assert body.count("(khác)") == 1
    links = _links(body)
    assert links["Mở mục này"] == f"/admin/fiction/fiction/{story.pk}/change/"
    assert links["Chọn bản sao lưu khác"] == f"{OLD}entry/{story.pk}/"
    assert links["Xem mọi chỗ khác của bản này"] == LIST


def _plain(part: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", part)).split())


def test_a_gone_record_with_others_beside_it(desktop: Desktop, owner: Client) -> None:
    story, shelf = make_fiction("Mèo"), make_collection()
    for name in ("A", "B"):
        people.add_credit(
            story.pk, mode=PRIVATE, person_id=make_person(name).pk, role=CreditRole.AUTHOR
        )
    add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    desktop.back_up()
    _purge(story)
    body = _body(owner, _record(story.pk))
    words = _words(body)
    assert (
        "Mục này không còn trên máy này. Đi cùng nó và cũng không còn: Mục trong bộ sưu tập: 1 · "
        "Người tham gia: 2."
    ) in words
    assert ONLY_TO_LOOK_GONE in words
    assert WAS_NSFW_GONE not in words
    links = _links(body)
    assert "Mở mục này" not in links
    assert links["Chọn bản sao lưu khác"] == OLD  # its own list is gone with it
    assert links["Xem mọi chỗ khác của bản này"] == LIST


def test_a_gone_record_alone(desktop: Desktop, owner: Client) -> None:
    story = make_fiction("Mèo")
    desktop.back_up()
    _purge(story)
    words = _words(_body(owner, _record(story.pk)))
    assert "Mục này không còn trên máy này." in words
    assert "Đi cùng nó" not in words


def test_a_record_in_the_trash_now(desktop: Desktop, owner: Client) -> None:
    story = make_fiction("Mèo")
    desktop.back_up()
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    body = _body(owner, _record(story.pk))
    assert "Mục này đang ở trong thùng rác." in _words(body)
    assert "Lấy lại thì mục này ra khỏi thùng rác." in _words(body)
    assert "chỉ để xem" not in _words(body)
    assert "Mở mục này" not in _links(body)
    assert _links(body)["Chọn bản sao lưu khác"] == f"{OLD}entry/{story.pk}/"


def test_an_equal_record_and_one_added_since(desktop: Desktop, owner: Client) -> None:
    story = make_fiction("Mèo")
    desktop.back_up()
    equal = _body(owner, _record(story.pk))
    assert "Nội dung khi đó giống hệt bây giờ." in _words(equal)
    assert "(khác)" not in equal
    added = make_fiction("Chó")
    new = _body(owner, _record(added.pk))
    assert "Khi đó chưa có mục này." in _words(new)
    assert "Mở mục này" in _links(new)


@pytest.mark.parametrize(
    ("since", "marked"),
    [
        ("gone", set()),  # every row differs: a colour on all of them says nothing
        ("new", set()),
        ("equal", set()),
        ("trashed", {"Nhận xét", "Vào thùng rác lúc"}),
        ("changed", {"Nhận xét"}),
    ],
)
def test_rows_are_marked_only_when_the_record_is_on_both_sides(
    desktop: Desktop, owner: Client, since: str, marked: set[str]
) -> None:
    story = make_fiction("Mèo")
    _review(story, "Cũ")
    desktop.back_up()
    if since in ("trashed", "changed"):
        _review(story, "Mới")
    if since == "trashed":
        vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    elif since == "gone":
        _purge(story)
    elif since == "new":
        story = make_fiction("Chó")
    body = _body(owner, _record(story.pk))
    rows = re.findall(r"<tr([^>]*)><td>(.*?)</td>", body)
    assert len(rows) > 5
    assert {text for text in (field for _, field in rows) if "(khác)" in text} == {
        f"{field} (khác)" for field in marked
    }
    assert {field for attributes, field in rows if "differs" in attributes} == {
        f"{field} (khác)" for field in marked
    }


@pytest.mark.parametrize("gone", [True, False])
def test_it_had_the_nsfw_mark_then(desktop: Desktop, owner: Client, gone: bool) -> None:
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    words = _words(_body(owner, _record(story.pk)))
    assert WAS_NSFW not in words  # it still has it
    if gone:
        _purge(story)
    else:
        vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=False, now=LATER)
    words = _words(_body(owner, _record(story.pk)))
    text, other = (WAS_NSFW_GONE, WAS_NSFW) if gone else (WAS_NSFW, WAS_NSFW_GONE)
    assert text in words
    if gone:
        assert words.index(text) < words.index(ONLY_TO_LOOK_GONE)
    assert other not in words


def test_only_a_record_with_a_page_that_opens_has_the_link(desktop: Desktop, owner: Client) -> None:
    story, movie, shelf = make_fiction("Mèo"), make_film("Phim"), make_collection()
    item = add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    credits = [
        people.add_credit(work.pk, mode=PRIVATE, person_id=make_person(role.label).pk, role=role)
        for work, role in ((story, CreditRole.AUTHOR), (movie, CreditRole.DIRECTOR))
    ]
    desktop.back_up()
    update_item(item.pk, mode=PRIVATE, changes={"note": "Mới"})
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)

    def link(entity: str, pk: UUID) -> str | None:
        return _links(_body(owner, _record(pk, entity))).get("Mở mục này")

    assert link("collection.collectionitem", item.pk) is None  # it has no page of its own
    assert link("people.credit", credits[0].pk) is None  # of a story in the trash
    address = link("people.credit", credits[1].pk)
    assert address == f"/admin/people/credit/{credits[1].pk}/change/"
    assert owner.get(address).status_code == 200


def test_an_entry_of_a_kind_this_app_does_not_know_has_no_page(
    desktop: Desktop, owner: Client
) -> None:
    story = make_fiction("Mèo")
    Entry.objects.filter(pk=story.pk).update(kind="later.thing")
    desktop.back_up()
    body = _body(owner, _record(story.pk))
    assert "Mục: Mèo" in _words(body)
    assert "Mở mục này" not in _links(body)


@pytest.mark.parametrize("entity", [ENTRY_ENTITY, "vault.unknown", "users.user"])
def test_an_unknown_record_is_not_found(desktop: Desktop, owner: Client, entity: str) -> None:
    desktop.back_up()
    assert owner.get(_record(uuid4(), entity)).status_code == 404


# --- an opening that fails -----------------------------------------------------------------------


def _clear(desktop: Desktop) -> None:
    desktop.file.unlink()


def _spoil(desktop: Desktop) -> None:
    desktop.file.write_bytes(b"no backup")


def _damaged(desktop: Desktop) -> None:
    desktop.reader.answer = {"problem": "damaged"}


def _newer(desktop: Desktop) -> None:
    desktop.reader.answer = {"problem": "newer"}


def _anothers(desktop: Desktop) -> None:
    desktop.reader.answer = {"machine": ["desktop", str(uuid4())], "records": []}


def _no_answer(desktop: Desktop) -> None:
    desktop.reader.error = TimeoutError(CANARY)


def _no_folder(desktop: Desktop) -> None:
    rmtree(desktop.folder)


def _sync_off(desktop: Desktop) -> None:
    Machine.objects.all().delete()


@pytest.mark.parametrize(
    ("spoil", "text"),
    [
        (_clear, CLEARED),
        (_spoil, NOT_OPENED),
        (_damaged, DAMAGED),
        (_newer, NEWER),
        (_anothers, ANOTHERS),
        (_no_answer, NOT_READ),
        (_no_folder, FOLDER),
        (_sync_off, NOT_ON),
    ],
)
def test_an_opening_that_fails_shows_the_backups_it_came_from(
    desktop: Desktop, owner: Client, spoil: Callable[[Desktop], None], text: str
) -> None:
    story, gone = make_fiction("Mèo"), make_fiction("Chó")
    desktop.back_up()
    services.backup_now(now=AT + timedelta(days=1))
    _purge(gone)
    spoil(desktop)
    lists_are_readable = text not in (FOLDER, NOT_ON)
    for url, intro, prefix in (
        (LIST, INTRO, OLD),
        (_record(story.pk), INTRO_OF_MEO, OLD),
        (_record(gone.pk), INTRO, OLD),
        (_record(uuid4(), "vault.tag"), INTRO, OLD),
    ):
        body = _body(owner, url)
        [note] = re.findall(r'<p class="errornote" role="alert">(.*?)</p>', body)
        assert html.unescape(note) == text
        assert (intro in _words(body)) is lists_are_readable
        assert NO_BACKUP not in _words(body)
        if lists_are_readable:
            assert _links(body)["21/12/2026 08:15"].startswith(f"{prefix}20261221-081532/")
    entry_links = _links(_body(owner, _record(story.pk)))
    if lists_are_readable:
        assert entry_links["21/12/2026 08:15"].endswith(f"/{ENTRY_ENTITY}/{story.pk}/")


def test_another_one_is_being_opened(
    desktop: Desktop, owner: Client, last_opened: LastOpened
) -> None:
    desktop.back_up()
    with last_opened.one_opening():
        assert OPENING in _words(_body(owner, LIST))


def test_a_search_that_fails_says_so_there_too(desktop: Desktop, owner: Client) -> None:
    make_fiction("Mèo")
    desktop.back_up()

    def fail(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if 'FROM "vault_taggroup"' in sql:
            raise DatabaseError(CANARY)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(fail):
        body = _body(owner, LIST, {"q": CANARY})
    assert NOT_READ in _words(body)
    assert CANARY not in body


# --- privacy -----------------------------------------------------------------------------------


def _asks(story: UUID) -> list[tuple[str, dict[str, str] | None]]:
    """Every page, the search and a record POST; each also with an entry, a record and a backup
    nobody has."""
    return [
        (OLD, None),
        (f"{OLD}entry/{story}/", None),
        (f"{OLD}entry/{uuid4()}/", None),
        (LIST, None),
        (LIST, {"q": CANARY, "page": "2"}),
        (f"{OLD}20200101-000000/", None),
        (f"{OLD}nothing/", {"q": CANARY}),
        (_record(story), None),
        (_record(story), {"here_rev": str(uuid4()), "pick-fiction.fiction.review": "there"}),
        (_record(uuid4()), None),
        (_record(uuid4(), "users.user"), None),
        (f"{OLD}20200101-000000/{ENTRY_ENTITY}/{story}/", None),
    ]


def _send(client: Client, url: str, form: dict[str, str] | None, **extra: Any) -> Any:
    return client.get(url, **extra) if form is None else client.post(url, form, **extra)


def _assert_pin_page(response: Any, url: str) -> None:
    assert response.status_code == 302, url
    assert response["Location"] == f"{PIN_PAGE}?next={quote(url, safe='')}"
    assert response.content == b""


def test_without_the_pin_every_page_asks_for_it_and_nothing_is_read(
    desktop: Desktop, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    client = make_owner_client()
    unlock(client)
    _body(client, LIST)
    assert client.post("/privacy/lock/").status_code == 302
    desktop.reader.given.clear()

    def touched(*args: object) -> None:
        pytest.fail("the folder was looked at")

    for name in ("chosen_base_dir", "sync_base_dir", "backup_folder"):
        monkeypatch.setattr(adapters, name, touched)
    statements: list[str] = []

    def note(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        statements.append(sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(note):
        for url, form in _asks(story.pk):
            _assert_pin_page(_send(client, url, form), url)
    assert desktop.reader.given == []
    # The session and the account, nothing of the vault.
    assert not [sql for sql in statements if '"vault_' in sql or '"sync_' in sql]


def test_without_a_login_every_page_asks_for_it(desktop: Desktop) -> None:
    for url, form in _asks(uuid4()):
        assert _send(Client(), url, form)["Location"].startswith("/admin/login/")


def test_after_the_pin_the_owner_is_where_they_were_going(desktop: Desktop) -> None:
    story = make_fiction("Mèo")
    desktop.back_up()
    client = make_owner_client()
    address = client.get(_record(story.pk))["Location"]
    assert client.get(address).status_code == 200
    answer = client.post(PIN_PAGE, {"pin": "271828", "next": _record(story.pk)})
    assert answer["Location"] == _record(story.pk)
    assert "Truyện: Mèo" in _words(_body(client, answer["Location"]))


def test_with_the_pin_the_names_show(desktop: Desktop, owner: Client) -> None:
    """Positive control of the tests here and of the canary scan."""
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    _review(story, "Mới")
    for url in (f"{OLD}entry/{story.pk}/", LIST, _record(story.pk)):
        assert CANARY in _body(owner, url)


def _while_the_page_is_made(monkeypatch: pytest.MonkeyPatch, act: Callable[[], object]) -> None:
    """`act` once, at the first look at the sync folder: on every page, also when the backup is
    still in memory."""
    real = adapters.chosen_base_dir
    to_do = [act]

    def chosen_base_dir() -> Path | None:
        if to_do:
            to_do.pop()()
        return real()

    monkeypatch.setattr(adapters, "chosen_base_dir", chosen_base_dir)


@pytest.fixture(params=["first opened", "still in memory"])
def is_open(request: pytest.FixtureRequest) -> bool:
    return bool(request.param == "still in memory")


ENDS_MEANWHILE = ("lock", "idle", "passive")


@pytest.mark.parametrize("how", ENDS_MEANWHILE)
@pytest.mark.parametrize("what", ["list", "search", "record", "unknown record", "error", "backups"])
def test_the_pin_ends_while_the_page_is_being_made(
    desktop: Desktop,
    monkeypatch: pytest.MonkeyPatch,
    is_open: bool,
    how: str,
    what: str,
) -> None:
    clock = _Clock(user_services.clock.now())
    monkeypatch.setattr(user_services, "clock", clock)
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    _review(story, "Mới")
    client = make_owner_client()
    unlock(client)
    if is_open:
        assert CANARY in _body(client, LIST)
    if what == "error":
        rmtree(desktop.folder)
    url, form = {
        "list": (LIST, None),
        "search": (LIST, {"q": CANARY}),
        "record": (_record(story.pk), None),
        "unknown record": (_record(uuid4()), None),
        "error": (_record(story.pk), None),
        "backups": (f"{OLD}entry/{story.pk}/", None),
    }[what]
    old_key = client.session.session_key
    extra: dict[str, Any] = {}

    def lock() -> None:
        other = Client()  # another tab of the same browser
        other.cookies["sessionid"] = str(old_key)
        assert other.post("/privacy/lock/").status_code == 302

    def time_passes() -> None:
        clock.current += user_selectors.IDLE_TIMEOUT

    if how == "passive":
        extra = {"headers": {"X-PV-Passive": "1"}}
    _while_the_page_is_made(monkeypatch, lock if how == "lock" else time_passes)
    _assert_pin_page(_send(client, url, form, **extra), url)
    if how == "lock":  # and the old session did not come back
        assert not Session.objects.filter(session_key=old_key).exists()


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


def test_no_name_in_an_address_a_title_or_a_log(
    desktop: Desktop, owner: Client, caplog: pytest.LogCaptureFixture
) -> None:
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    _review(story, "Mới")
    with caplog.at_level(logging.DEBUG):
        for url, form in _asks(story.pk):
            response = _send(owner, url, form)
            if response.status_code == 404:
                continue
            body = response.content.decode()
            assert "<title>Personal Vault</title>" in body
            assert "<h1>Bản cũ</h1>" in body
            for address in re.findall(r'(?:href|action|src)="([^"]*)"', body):
                assert CANARY not in address
            assert response["Cache-Control"].count("no-store") == 1
    assert CANARY not in caplog.text


@pytest.fixture
def reports() -> Iterator[list[str]]:
    """Django's error report of each request that failed."""
    found: list[str] = []

    def write(request: HttpRequest, **kwargs: Any) -> None:
        found.append(ExceptionReporter(request, *sys.exc_info()).get_traceback_html())

    got_request_exception.connect(write)
    yield found
    got_request_exception.disconnect(write)


def test_the_report_of_a_page_that_fails_hides_the_values(
    desktop: Desktop, owner: Client, reports: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The very last question fails, when the page with every name is ready."""
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    _review(story, "Mới")
    is_ready: list[bool] = []
    desktop.reader.meanwhile = lambda: is_ready.append(True)

    def fail(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if is_ready and 'FROM "django_session"' in sql:
            raise DatabaseError("no session")
        return execute(sql, params, many, context)

    owner.raise_request_exception = False
    with caplog.at_level(logging.DEBUG), connection.execute_wrapper(fail):
        assert owner.post(LIST, {"q": CANARY}).status_code == 500
    [report] = reports
    assert "no session" in report
    assert "is_still_private" in report
    assert CANARY not in report
    assert CANARY not in caplog.text


@pytest.mark.parametrize("what", ["name of the entry", "own page"])
def test_the_report_of_a_read_that_fails_hides_the_values(
    desktop: Desktop,
    owner: Client,
    reports: list[str],
    caplog: pytest.LogCaptureFixture,
    what: str,
) -> None:
    """The reads beside the comparison: the entry the backups are for, and the admin's own look
    for the record's page."""
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    _review(story, "Mới")
    url, sql_parts = {
        "name of the entry": (f"{OLD}entry/{story.pk}/", ('FROM "vault_entryname"',)),
        "own page": (_record(story.pk), ('FROM "fiction_fiction"', 'JOIN "vault_entry"')),
    }[what]
    failed: list[str] = []

    def fail(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if all(part in sql for part in sql_parts):
            failed.append(sql)
            raise DatabaseError(f"damaged near {CANARY}")
        return execute(sql, params, many, context)

    owner.raise_request_exception = False
    with caplog.at_level(logging.DEBUG), connection.execute_wrapper(fail):
        assert owner.get(url).status_code == 500
    assert len(failed) == 1
    [report] = reports
    assert ("_own_page" if what == "own page" else "entry_name_now") in report
    assert "DatabaseError" in caplog.text
    assert CANARY not in report
    assert CANARY not in caplog.text


@pytest.mark.parametrize("template", ["old_list.html", "old_record.html", "old_backups.html"])
def test_the_report_of_a_template_that_fails_hides_the_values(
    desktop: Desktop,
    owner: Client,
    reports: list[str],
    settings: Settings,
    tmp_path: Path,
    template: str,
) -> None:
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    _review(story, "Mới")
    broken = tmp_path / "templates" / "sync" / template
    broken.parent.mkdir(parents=True)
    text = "{{ q }}{{ name }}{{ version.name }}{% include 'nowhere.html' %}"
    broken.write_text(text, encoding="utf-8")
    [engine] = settings.TEMPLATES
    settings.TEMPLATES = [{**engine, "DIRS": [str(broken.parent.parent)]}]
    owner.raise_request_exception = False
    url, form = {
        "old_list.html": (LIST, {"q": CANARY}),
        "old_record.html": (_record(story.pk), None),
        "old_backups.html": (f"{OLD}entry/{story.pk}/", None),
    }[template]
    assert _send(owner, url, form).status_code == 500
    [report] = reports
    assert CANARY not in report


def test_a_page_is_not_changed_by_being_looked_at(desktop: Desktop, owner: Client) -> None:
    story = make_fiction("Mèo")
    desktop.back_up()
    for url in (OLD, f"{OLD}entry/{story.pk}/"):
        assert owner.post(url).status_code == 405


def test_the_general_list_comes_back_for_a_record_that_only_the_other_side_had(
    desktop: Desktop, owner: Client
) -> None:
    """Gone without any delete known here: still its page, still the general list."""
    story = make_fiction("Mèo")
    desktop.back_up()
    forget(story.pk)
    assert _links(_body(owner, _record(story.pk)))["Chọn bản sao lưu khác"] == OLD


def test_a_folder_that_cannot_be_read_right_now(
    desktop: Desktop, owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop.back_up()
    with monkeypatch.context() as patch:
        make_unreadable(patch, desktop.folder / "PV-Backup")
        assert FOLDER in _words(_body(owner, OLD))
    assert INTRO in _words(_body(owner, OLD))
