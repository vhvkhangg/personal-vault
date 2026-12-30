"""No id where the owner reads (docs/plans/gaps-14-admin-names.md).

Django writes `str(obj)` on its pages, which is the id of most records (`.claude/rules/privacy.md`:
logs and the history store it). Every model of the admin is walked through here, so that a new
module is covered by itself: one without a line in `KINDS` fails.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db.models import Model
from django.test import Client, RequestFactory
from django.urls import reverse

from apps.collection import services as collections
from apps.collection.tests.factories import make_collection
from apps.feed import services as feed
from apps.feed.adapters import FetchAnswer
from apps.feed.models import Item
from apps.feed.tests.factories import FakeFetcher, article, rss, rss_item, source
from apps.fiction import services as fiction
from apps.fiction.tests.factories import make_fiction
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.finance import services as finance
from apps.finance.models import LedgerFlow, Wallet
from apps.finance.tests.factories import book, make_category, make_wallet, transfer
from apps.knowledge.tests.factories import make_note
from apps.location.models import Province, Ward
from apps.location.tests.factories import make_place
from apps.media import services as media
from apps.media.tests.factories import configure_drive, picture_bytes, upload
from apps.people import services as people
from apps.people.models import CreditRole, FollowStatus, Person, Platform
from apps.people.tests.factories import make_account, make_person, tiktok
from apps.reader.models import LinkStatus, Page, PageLink
from apps.sync.models import Conflict, ConflictKind, Machine
from apps.users.models import User
from apps.vault import services as vault
from apps.vault.admin_kit import BULK_GONE_MESSAGE, EntryAdminMixin
from apps.vault.models import (
    NAME_MAX_LENGTH,
    Country,
    Currency,
    EntryName,
    Language,
    SyncChange,
    TagGroup,
)
from shared.privacy import REQUEST_MODE_ATTR, PrivacyMode
from tests.canary.test_admin_canary import _hold
from tests.helpers import make_owner_client, unlock
from tests.test_number_boxes import _read

PRIVATE = PrivacyMode.PRIVATE
CANARY = "CANARY-PRIVATE"
NOW = datetime(2026, 12, 12, 18, tzinfo=UTC)
START, DEC_1 = date(2026, 1, 1), date(2026, 12, 1)
UUID_TEXT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|\b[0-9a-f]{32}\b", re.I)
SPOKEN = ("aria-label", "alt", "title")  # what a screen reader reads of a tag

# --- a made-up record of every model ------------------------------------------------------


def _chapter(n: int) -> Model:
    return fiction.add_chapter(make_fiction(f"Truyện {n}").pk, mode=PRIVATE, number=Decimal(10 + n))


def _episode(n: int) -> Model:
    film_id = make_film(f"Phim {n}").pk
    return film.add_episodes(film_id, mode=PRIVATE, season=2, first=n, last=n)[0]


def _credit(n: int) -> Model:
    return people.add_credit(
        make_fiction(f"Truyện {n}").pk,
        mode=PRIVATE,
        person_id=make_person(f"Người {n}").pk,
        role=CreditRole.AUTHOR,
    )


def _decision(n: int) -> Model:
    account = make_account(f"Tài khoản {n}", handle=f"tai_khoan_{n}")
    return people.add_decision(
        account.pk, mode=PRIVATE, now=NOW, status=FollowStatus.FOLLOWED, decided_on=DEC_1
    )


def _ledger_entry(n: int) -> Model:
    wallet = make_wallet(f"Ví {n}", opened_on=START)
    return book(wallet, make_category(f"Danh mục {n}"), "45000", occurred_on=DEC_1)


def _repeat(n: int) -> Model:
    return finance.create_recurring(
        mode=PRIVATE,
        now=NOW,
        name=f"Khoản {n}",
        flow=LedgerFlow.EXPENSE,
        wallet_id=make_wallet(f"Ví {n}", opened_on=START).pk,
        category_id=make_category(f"Danh mục {n}").pk,
        amount="1000",
        first_on=DEC_1,
    )


def _picture(n: int) -> Model:
    place = make_place(f"Địa điểm {n}")
    data = picture_bytes(size=(20 + n, 20))
    return media.add_media(place.pk, mode=PRIVATE, files=[upload(data=data)], now=NOW)[0]


def _item(n: int) -> Model:
    url = f"https://feed.test/{n}"
    row = source(url=url, name=f"Nguồn {n}")
    text = rss(rss_item(f"key-{n}", title=f"Bài {n}", url=f"https://feed.test/bai/{n}"))
    fetcher = FakeFetcher({url: FetchAnswer(200, text)})
    feed.fetch_sources([row.pk], mode=PRIVATE, now=NOW, fetcher=fetcher)
    return Item.objects.get(title=f"Bài {n}")


def _page(n: int) -> Page:
    return Page.objects.create(
        source="ideaverse", path=f"Trang {n}.md", title=f"Trang {n}", folder="CORE", position=n,
        size=10, modified_at=NOW, scanned_at=NOW, html="<p>Trang thử</p>",
    )  # fmt: skip


def _page_link(n: int) -> Model:
    return PageLink.objects.create(
        page=_page(n), order=1, line=1, target=f"Đích {n}", heading="", embed=False,
        markdown=False, status=LinkStatus.OK,
    )  # fmt: skip


def _conflict(n: int) -> Model:
    return Conflict.objects.get(
        pk=_hold(make_fiction(f"Truyện {n}"), ConflictKind.BOTH_EDITED, chapter_count=n)
    )


def _change(n: int) -> Model:
    story = make_fiction(f"Truyện {n}")
    return SyncChange.objects.filter(entity_id=story.pk).latest("pk")


def _machine(n: int) -> Model:
    return Machine.objects.get()  # one row, made with the sync folder


def _group(n: int) -> TagGroup:
    return vault.create_group(mode=PRIVATE, name=f"Nhóm {n}")


def _tag(n: int) -> Model:
    return vault.create_tag(_group(n).pk, mode=PRIVATE, name=f"Tag {n}")


def _arc(n: int) -> Model:
    return vault.add_arc(make_fiction(f"Truyện {n}").pk, mode=PRIVATE, name=f"Đại hội {n}")


def _seeded(model: type[Model]) -> Callable[[int], Model]:
    return lambda n: model._default_manager.order_by("pk")[n]


@dataclass(frozen=True)
class Kind:
    """How to make record number `n`, what a page calls it, and what the owner types to add one."""

    make: Callable[[int], Any]
    name: Callable[[Any, int], str]
    add: Callable[[], dict[str, object]] | None = None


def _is(text: str) -> Callable[[Any, int], str]:
    return lambda row, n: text.format(n=n)


def _own_text(row: Any, n: int) -> str:
    return str(row)  # a real `__str__`: public data, or the name of this machine


KINDS: dict[str, Kind] = {
    "auth.group": Kind(
        lambda n: Group.objects.create(name=f"Nhóm {n}"), _is("Nhóm {n}"), lambda: {"name": "Mới"}
    ),
    "collection.collection": Kind(
        lambda n: make_collection(f"Bộ {n}"), _is("Bộ {n}"), lambda: {"name": "Bộ mới"}
    ),
    "feed.article": Kind(
        lambda n: article(name=f"Bài {n}", url=f"https://bai.test/{n}"),
        _is("Bài {n}"),
        lambda: {"name": "Bài mới", "url": "https://bai.test/moi"},
    ),
    "feed.item": Kind(_item, _is("Bài {n}")),
    "feed.source": Kind(
        lambda n: source(name=f"Nguồn {n}", url=f"https://feed.test/{n}"),
        _is("Nguồn {n}"),
        lambda: {"name": "Nguồn mới", "url": "https://feed.test/moi"},
    ),
    "fiction.chapter": Kind(
        _chapter,
        lambda row, n: f"Chương {10 + n}",
        lambda: {"story": make_fiction("Truyện cha").pk, "number": "7"},
    ),
    "fiction.fiction": Kind(
        lambda n: make_fiction(f"Truyện {n}"),
        _is("Truyện {n}"),
        lambda: {"name": "Truyện mới", "format": "text"},
    ),
    "film.episode": Kind(
        _episode,
        _is("Mùa 2 tập {n}"),
        lambda: {"film": make_film("Phim cha").pk, "season": "1", "first": "7"},
    ),
    "film.film": Kind(
        lambda n: make_film(f"Phim {n}"),
        _is("Phim {n}"),
        lambda: {"name": "Phim mới", "format": "series", "style": "live_action"},
    ),
    "finance.category": Kind(
        lambda n: make_category(f"Danh mục {n}"),
        _is("Danh mục {n} mẫu"),
        lambda: {"name": "Danh mục mới", "flow": "expense"},
    ),
    "finance.ledgerentry": Kind(
        _ledger_entry,
        _is("01/12/2026 · Danh mục {n} mẫu · 45 000 VND"),  # an amount as the list writes it
        lambda: {
            "wallet": make_wallet("Ví cha", opened_on=START).pk,
            "category": make_category("Danh mục cha").pk,
            "amount": "45000",
            "occurred_on": "02/12/2026",
        },
    ),
    "finance.recurring": Kind(
        _repeat,
        _is("Khoản {n}"),
        lambda: {
            "name": "Khoản mới",
            "wallet": make_wallet("Ví cha", opened_on=START).pk,
            "category": make_category("Danh mục cha").pk,
            "amount": "1000",
            "first_on": "01/12/2026",
        },
    ),
    "finance.wallet": Kind(
        lambda n: make_wallet(f"Ví {n}"),
        _is("Ví {n} mẫu"),
        lambda: {
            "name": "Ví mới",
            "wallet_type": "cash",
            "opening_balance_text": "1500000",
            "opened_on": "01/12/2026",
        },
    ),
    "knowledge.note": Kind(
        lambda n: make_note(f"Ghi chú {n}"), _is("Ghi chú {n}"), lambda: {"name": "Ghi chú mới"}
    ),
    "location.place": Kind(
        lambda n: make_place(f"Địa điểm {n}"), _is("Địa điểm {n}"), lambda: {"name": "Chỗ mới"}
    ),
    "location.province": Kind(_seeded(Province), _own_text),
    "location.ward": Kind(_seeded(Ward), _own_text),
    "media.media": Kind(
        _picture,
        _is("Ảnh của Địa điểm {n} (Địa điểm)"),
        lambda: {"entry": make_place("Chỗ có ảnh").pk, "pictures": upload()},
    ),
    "people.account": Kind(
        lambda n: make_account(f"Tài khoản {n}", handle=f"tai_khoan_{n}"),
        _is("Tài khoản {n}"),
        lambda: {"name": "Tài khoản mới", "platform": tiktok().pk, "handle": "moi"},
    ),
    "people.credit": Kind(
        _credit,
        _is("Người {n} · Tác giả"),
        lambda: {
            "work": make_fiction("Truyện cha").pk,
            "person": make_person("Người cha").pk,
            "role": "author",
        },
    ),
    "people.followdecision": Kind(
        _decision,
        lambda row, n: f"Tài khoản {n} · {FollowStatus.FOLLOWED.label} · 01/12/2026",
    ),
    "people.person": Kind(
        lambda n: make_person(f"Người {n}"),
        _is("Người {n}"),
        lambda: {"name": "Người mới", "role": "creator"},
    ),
    "people.platform": Kind(
        _seeded(Platform), lambda row, n: str(row.name), lambda: {"name": "Nền tảng mới"}
    ),
    "reader.page": Kind(_page, _is("Trang {n}")),
    "reader.pagelink": Kind(_page_link, _is("Đích {n}")),
    "sync.conflict": Kind(_conflict, _is("Bản ghi chính")),
    "sync.machine": Kind(_machine, _own_text),
    "users.user": Kind(lambda n: get_user_model().objects.get(), _is("owner")),
    "vault.country": Kind(_seeded(Country), _own_text),
    "vault.currency": Kind(_seeded(Currency), _own_text),
    "vault.language": Kind(_seeded(Language), _own_text),
    "vault.syncchange": Kind(_change, _is("Bản ghi chính")),
    "vault.tag": Kind(_tag, _is("Tag {n}"), lambda: {"group": _group(9).pk, "name": "Tag mới"}),
    "vault.taggroup": Kind(_group, _is("Nhóm {n}"), lambda: {"name": "Nhóm mới", "position": "0"}),
    "vault.workarc": Kind(
        _arc,
        _is("Đại hội {n}"),
        lambda: {"entry": make_fiction("Truyện cha").pk, "name": "Giai đoạn mới"},
    ),
}
WITHOUT_PAGES = {
    "assistant.chunk": "no list and no page of a row: only the search, look-up and ask pages",
}
# Their pages show what a change is about by its id, on purpose: a change holds no name
# (docs/modules/sync.md → Slice 1). The id of the row itself still never shows.
ID_COLUMNS = {
    "sync.conflict": ("entity_id",),
    "vault.syncchange": ("entity_id", "base_rev", "rev"),
}


def _registered(label: str) -> admin.ModelAdmin[Any]:
    [found] = [
        page for model, page in admin.site._registry.items() if model._meta.label_lower == label
    ]
    return found


# --- what the owner reads -----------------------------------------------------------------


class _Seen(HTMLParser):
    """The text of a page and the attributes a screen reader reads, apart from its `<title>`."""

    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []
        self.spoken: list[str] = []
        self.title = ""
        self._inside: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.spoken += [value for name, value in attrs if name in SPOKEN and value]
        if tag in ("script", "style", "title"):
            self._inside.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self._inside and self._inside[-1] == tag:
            self._inside.pop()

    def handle_data(self, data: str) -> None:
        if self._inside == ["title"]:
            self.title += data
        elif not self._inside:
            self.text.append(data)


def _seen(response: Any) -> _Seen:
    page = _Seen()
    page.feed(response.content.decode())
    return page


def _text(response: Any) -> str:
    return " ".join(" ".join(_seen(response).text).split())


def _hidden_boxes(response: Any) -> dict[str, list[str]]:
    """The hidden boxes of a question, sent back when the owner says yes."""
    boxes: dict[str, list[str]] = {}
    found = re.findall(
        r'<input type="hidden" name="([^"]+)" value="([^"]*)"', response.content.decode()
    )
    for name, value in found:
        boxes.setdefault(name, []).append(value)
    return boxes


class _Walk:
    """Opens the pages of one model as the owner does, and notes each id they show."""

    def __init__(self, client: Client, label: str) -> None:
        self.client, self.label = client, label
        self.page = _registered(label)
        self.prefix = "admin:" + label.replace(".", "_")
        self.allowed: set[str] = set()
        self.problems: list[str] = []
        request = RequestFactory().get("/admin/")
        request.user = User(is_staff=True, is_superuser=True)
        setattr(request, REQUEST_MODE_ATTR, PRIVATE)
        self.adds = self.page.has_add_permission(request)
        self.changes = self.page.has_change_permission(request)
        self.deletes = self.page.has_delete_permission(request)
        self.deletes_several = "delete_selected" in self.page.get_actions(request)

    def url(self, page: str, row: Any = None) -> str:
        return reverse(f"{self.prefix}_{page}", args=[] if row is None else [row.pk])

    def allow_id_columns(self, row: Any) -> None:
        self.allowed |= {str(getattr(row, name)) for name in ID_COLUMNS.get(self.label, ())}

    def look(self, where: str, response: Any) -> Any:
        assert response.status_code == 200, (self.label, where)
        seen = _seen(response)
        for part, texts in (("text", seen.text), ("attribute", seen.spoken)):
            shown = set(UUID_TEXT.findall(" ".join(texts))) - self.allowed
            self.problems += [f"{self.label}, {where}, {part}: {found}" for found in shown]
        assert seen.title.strip() == "Personal Vault", (self.label, where)
        return response

    def done(self, where: str, response: Any) -> None:
        """A page after an act, which says that the act was done."""
        assert re.search(r'<li class="[^"]*\bsuccess"', response.content.decode()), (
            self.label,
            where,
        )
        self.look(where, response)

    def save(self, row: Any, button: str) -> None:
        url = self.url("change", row)
        data = _read(self.client.get(url)).data
        self.done(f"after {button} of a change", self.client.post(url, {**data, button: "1"},
                                                                  follow=True))  # fmt: skip

    def add(self, typed: dict[str, object]) -> None:
        url = self.url("add")
        opened = self.look("add", self.client.get(url))
        data = {} if self.label == "media.media" else _read(opened).data
        self.done("after adding", self.client.post(url, {**data, **typed}, follow=True))

    def ask_several(self, rows: list[Any]) -> Any:
        chosen = {"action": "delete_selected", "_selected_action": [str(row.pk) for row in rows]}
        return self.look("delete several", self.client.post(self.url("changelist"), chosen))


@pytest.fixture
def owner(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Client:
    """The owner with the PIN, which shows the most, on a machine with a sync folder."""
    configure_drive(settings, tmp_path / "drive", monkeypatch)
    client = make_owner_client()
    unlock(client)
    return client


def test_every_model_of_the_admin_is_walked_or_named_with_a_reason() -> None:
    registered = {model._meta.label_lower for model in admin.site._registry}
    assert set(KINDS) | set(WITHOUT_PAGES) == registered
    assert not set(KINDS) & set(WITHOUT_PAGES)


@pytest.mark.django_db
@pytest.mark.parametrize("label", KINDS)
def test_no_page_of_a_model_shows_an_id(label: str, owner: Client) -> None:
    kind, walk = KINDS[label], _Walk(owner, label)
    first, second = kind.make(1), kind.make(2)
    for row in walk.page.model._default_manager.all()[:200] if label in ID_COLUMNS else ():
        walk.allow_id_columns(row)

    walk.look("list", owner.get(walk.url("changelist")))
    for page in ("change", "history"):
        walk.look(page, owner.get(walk.url(page, first)))
    if walk.changes:
        for button in ("_save", "_continue", *(["_addanother"] if walk.adds else [])):
            walk.save(first, button)
        walk.look("history after a change", owner.get(walk.url("history", first)))
    if walk.adds:
        assert kind.add is not None, f"{label}: say in KINDS what the owner types to add one"
        walk.add(kind.add())
    if walk.deletes_several:
        walk.ask_several([first, second])
        asked = _hidden_boxes(walk.ask_several([second]))
        walk.done("after deleting several", owner.post(walk.url("changelist"), asked, follow=True))
    if walk.deletes:
        asked = _hidden_boxes(walk.look("delete", owner.get(walk.url("delete", first))))
        walk.done("after deleting", owner.post(walk.url("delete", first), asked, follow=True))

    assert walk.problems == []
    if str(first) == str(first.pk):  # the history keeps an id, never a name
        assert all(UUID_TEXT.fullmatch(entry.object_repr) for entry in LogEntry.objects.all())


@pytest.mark.django_db
@pytest.mark.parametrize("label", KINDS)
def test_a_page_calls_a_record_by_its_name(label: str, owner: Client) -> None:
    kind, walk = KINDS[label], _Walk(owner, label)
    row = kind.make(1)
    name = kind.name(row, 1)
    shown = escape(name)

    change = owner.get(walk.url("change", row)).content.decode()
    history = owner.get(walk.url("history", row)).content.decode()

    assert f"<h2>{shown}</h2>" in change
    assert f'<li aria-current="page">{shown}</li>' in change
    step = f'<a href="{walk.url("change", row)}">{shown}</a></li>'
    assert step in history
    if walk.deletes:
        assert step in owner.get(walk.url("delete", row)).content.decode()


# --- the sentences --------------------------------------------------------------------------


def _message(response: Any) -> str:
    [found] = [str(message) for message in response.context["messages"]]
    return found


@pytest.mark.django_db
def test_saving_a_place_says_what_was_done_and_no_id(owner: Client) -> None:
    add = reverse("admin:location_place_add")
    typed = _read(owner.get(add)).data
    said = {
        button: _message(owner.post(add, {**typed, "name": f"Chỗ {button}", button: "1"},
                                    follow=True))
        for button in ("_save", "_continue", "_addanother")
    }  # fmt: skip
    assert said == {
        "_save": "Đã thêm địa điểm.",
        "_continue": "Đã thêm địa điểm. Bạn có thể sửa tiếp bên dưới.",
        "_addanother": "Đã thêm địa điểm. Bạn có thể thêm địa điểm khác bên dưới.",
    }

    change = reverse("admin:location_place_change", args=[make_place().pk])
    said = {
        button: _message(
            owner.post(change, {**_read(owner.get(change)).data, button: "1"}, follow=True)
        )
        for button in said
    }
    assert said == {
        "_save": "Đã lưu địa điểm.",
        "_continue": "Đã lưu địa điểm. Bạn có thể sửa tiếp bên dưới.",
        "_addanother": "Đã lưu địa điểm. Bạn có thể thêm địa điểm khác bên dưới.",
    }


@pytest.mark.django_db
def test_an_entry_goes_to_the_trash_by_its_name(owner: Client) -> None:
    url = reverse("admin:fiction_fiction_delete", args=[make_fiction("Truyện A").pk])
    asked = owner.get(url)
    assert "Bỏ truyện “Truyện A” vào Thùng rác?" in _text(asked)
    assert "Truyện A → Thùng rác" in _text(asked)
    assert "Bạn có chắc" not in _text(asked)
    done = owner.post(url, _hidden_boxes(asked), follow=True)
    assert _message(done) == "Đã bỏ truyện vào Thùng rác."


@pytest.mark.django_db
def test_several_entries_go_to_the_trash_by_their_names(owner: Client) -> None:
    rows = [make_fiction(f"Truyện {letter}") for letter in "ABC"]
    walk = _Walk(owner, "fiction.fiction")
    asked = walk.ask_several(rows)
    assert "Bỏ 3 truyện này vào Thùng rác?" in _text(asked)
    for letter in "ABC":
        assert f"Truyện {letter} → Thùng rác" in _text(asked)
    done = owner.post(walk.url("changelist"), _hidden_boxes(asked), follow=True)
    assert _message(done) == "Đã bỏ 3 truyện vào Thùng rác."

    alone = walk.ask_several([make_fiction("Truyện D")])
    assert "Bỏ truyện “Truyện D” vào Thùng rác?" in _text(alone)
    done = owner.post(walk.url("changelist"), _hidden_boxes(alone), follow=True)
    assert _message(done) == "Đã bỏ truyện vào Thùng rác."


def test_every_entry_admin_deletes_several_by_moving_them_to_the_trash() -> None:
    """Django's own action of the same name takes the place of one that `actions` leaves out."""
    pages = [page for page in admin.site._registry.values() if isinstance(page, EntryAdminMixin)]
    assert pages
    missing = [
        type(page).__name__ for page in pages if "delete_selected" not in (page.actions or ())
    ]
    assert missing == []


@pytest.mark.django_db
def test_deleting_for_good_says_what_was_deleted(owner: Client) -> None:
    walk = _Walk(owner, "fiction.chapter")
    rows = [_chapter(n) for n in (1, 2, 3)]
    asked = owner.get(walk.url("delete", rows[0]))
    assert "Xóa hẳn chương này? Mục này không vào Thùng rác." in _text(asked)
    done = owner.post(walk.url("delete", rows[0]), _hidden_boxes(asked), follow=True)
    assert _message(done) == "Đã xóa chương."

    asked = walk.ask_several(rows[1:])
    assert "Xóa hẳn các mục này? Chúng không vào Thùng rác." in _text(asked)
    done = owner.post(walk.url("changelist"), _hidden_boxes(asked), follow=True)
    assert _message(done) == "Đã xóa 2 chương."


@pytest.mark.django_db
def test_a_refused_delete_calls_the_wallet_by_its_name(owner: Client) -> None:
    wallet = make_wallet("Ví dùng", opened_on=START)
    book(wallet, make_category(), "45000", occurred_on=DEC_1)
    page = _text(owner.get(reverse("admin:finance_wallet_delete", args=[wallet.pk])))
    assert "Xóa ví “Ví dùng mẫu” cần xóa cả các mục liên quan đang được bảo vệ sau:" in page
    assert UUID_TEXT.findall(page) == []


@pytest.mark.django_db
def test_a_refused_delete_of_several_names_the_wallet_and_deletes_nothing(owner: Client) -> None:
    used, unused = make_wallet("Ví dùng", opened_on=START), make_wallet("Ví trống")
    book(used, make_category(), "45000", occurred_on=DEC_1)
    walk = _Walk(owner, "finance.wallet")
    for rows in ([used, unused], [used]):
        chosen: dict[str, Any] = {
            "action": "delete_selected",
            "_selected_action": [str(row.pk) for row in rows],
        }
        for sent in (chosen, {**chosen, "post": "yes"}):
            page = _text(walk.look("refused", owner.post(walk.url("changelist"), sent)))
            assert "Ví dùng mẫu: Ví đã có giao dịch nên không xóa được" in page
            assert "Ví trống" not in page
            assert "vào Thùng rác?" not in page
    assert walk.problems == []
    assert Wallet.objects.filter(deleted_at=None).count() == 2


@pytest.mark.django_db
def test_rows_another_tab_has_just_trashed_are_gone(owner: Client) -> None:
    walk, story = _Walk(owner, "fiction.fiction"), make_fiction("Truyện A")
    chosen = {"action": "delete_selected", "_selected_action": [str(story.pk)]}
    confirmed = _hidden_boxes(walk.ask_several([story]))
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    for sent in (chosen, confirmed):
        answer = owner.post(walk.url("changelist"), sent, follow=True)
        assert _message(answer) == BULK_GONE_MESSAGE
        assert "vào Thùng rác?" not in _text(answer)


@pytest.mark.django_db
def test_after_deleting_the_owner_is_back_on_the_filtered_list(owner: Client) -> None:
    walk, story = _Walk(owner, "fiction.fiction"), make_fiction("Truyện A")
    kept = urlencode({"_changelist_filters": "format=text"})
    url = f"{walk.url('delete', story)}?{kept}"
    done = owner.post(url, _hidden_boxes(owner.get(url)))
    assert done["Location"] == f"{walk.url('changelist')}?format=text"


@pytest.mark.django_db
def test_a_record_that_is_gone_is_not_called_by_its_id(owner: Client) -> None:
    trashed, hidden = make_fiction("Truyện A"), make_fiction(f"Kín {CANARY}", nsfw=True)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    owner.post("/privacy/lock/")
    for pk in (trashed.pk, hidden.pk, uuid4()):
        for page in ("change", "history", "delete"):
            url = reverse(f"admin:fiction_fiction_{page}", args=[pk])
            answer = owner.get(url, follow=True)
            assert _message(answer) == "Không tìm thấy truyện này. Có thể mục đó đã bị xóa."
            assert UUID_TEXT.findall(_text(answer)) == []


@pytest.mark.django_db
def test_the_box_before_a_row_and_the_title_of_the_history_name_nothing(owner: Client) -> None:
    story = make_fiction("Truyện A")
    listed = _seen(owner.get(reverse("admin:fiction_fiction_changelist")))
    assert "Chọn mục này" in listed.spoken
    history = owner.get(reverse("admin:fiction_fiction_history", args=[story.pk]))
    assert "<h1>Lịch sử thay đổi</h1>" in history.content.decode()


@pytest.mark.django_db
def test_the_history_of_a_collection_does_not_call_its_items_by_id(owner: Client) -> None:
    shelf = make_collection("Bộ A")
    kept = collections.add_item(shelf.pk, mode=PRIVATE, entry_id=make_fiction("Truyện A").pk)
    gone = collections.add_item(shelf.pk, mode=PRIVATE, entry_id=make_fiction("Truyện B").pk)
    url = reverse("admin:collection_collection_change", args=[shelf.pk])
    data = _read(owner.get(url)).data
    prefix = {data[name][0]: name.removesuffix("-id") for name in data if name.endswith("-id")}
    data[f"{prefix[str(kept.pk)]}-note"] = ["Đọc trước"]
    data[f"{prefix[str(gone.pk)]}-DELETE"] = ["on"]
    assert owner.post(url, data).status_code == 302

    history = _text(owner.get(reverse("admin:collection_collection_history", args=[shelf.pk])))

    assert "Đã xóa mục trong bộ sưu tập." in history
    assert "cho mục trong bộ sưu tập." in history
    assert UUID_TEXT.findall(history) == []


# --- names that need care --------------------------------------------------------------------


@pytest.mark.django_db
def test_a_name_with_markup_is_written_as_text(owner: Client) -> None:
    name = "<b>Đậm</b> & “ngoặc”"
    walk, story = _Walk(owner, "fiction.fiction"), make_fiction(name)
    for response in (
        owner.get(walk.url("change", story)),
        owner.get(walk.url("history", story)),
        owner.get(walk.url("delete", story)),
        walk.ask_several([story]),
    ):
        assert "<b>Đậm" not in response.content.decode()
        assert name in _text(response)
    assert f"Bỏ truyện “{name}” vào Thùng rác?" in _text(owner.get(walk.url("delete", story)))


@pytest.mark.django_db
def test_a_long_name_is_cut_in_the_path_only(owner: Client) -> None:
    name = " ".join(["mười"] * 60)[:NAME_MAX_LENGTH]
    assert len(name) == 299
    walk, story = _Walk(owner, "fiction.fiction"), make_fiction(name)
    page = owner.get(walk.url("change", story)).content.decode()
    assert f"<h2>{name}</h2>" in page
    assert f'<li aria-current="page">{" ".join(["mười"] * 18)} …</li>' in page


@pytest.mark.django_db
def test_an_entry_without_a_name_is_a_dash(owner: Client) -> None:
    walk, story = _Walk(owner, "fiction.fiction"), make_fiction("Truyện A")
    EntryName.objects.filter(entry=story.pk).delete()  # as sync may leave it for a moment
    assert "<h2>—</h2>" in owner.get(walk.url("change", story)).content.decode()
    assert "Bỏ truyện “—” vào Thùng rác?" in _text(owner.get(walk.url("delete", story)))


@pytest.mark.django_db
def test_a_record_without_a_word_of_its_own_is_called_by_its_kind(owner: Client) -> None:
    link = _page_link(1)
    PageLink.objects.filter(pk=link.pk).update(target="")
    page = owner.get(reverse("admin:reader_pagelink_change", args=[link.pk])).content.decode()
    assert "<h2>liên kết</h2>" in page
    assert '<li aria-current="page">liên kết</li>' in page


@pytest.mark.django_db
def test_a_transfer_has_no_category_in_its_name(owner: Client) -> None:
    first, second = (make_wallet(f"Ví {n}", opened_on=START) for n in (1, 2))
    row = transfer(first, second, "45000", occurred_on=DEC_1)
    page = owner.get(reverse("admin:finance_ledgerentry_change", args=[row.pk])).content.decode()
    assert "<h2>01/12/2026 · 45 000 VND</h2>" in page


@pytest.mark.django_db
def test_a_refused_save_still_calls_the_record_what_it_is(owner: Client) -> None:
    story = make_fiction("Truyện A").pk
    row, _ = (fiction.add_chapter(story, mode=PRIVATE, number=Decimal(n)) for n in (1, 2))
    url = reverse("admin:fiction_chapter_change", args=[row.pk])
    refused = owner.post(url, {**_read(owner.get(url)).data, "number": "2"})
    assert refused.status_code == 200
    assert "<h2>Chương 1</h2>" in refused.content.decode()


# --- the small window beside a box ---------------------------------------------------------


def _handed(response: Any) -> dict[str, str]:
    assert response.status_code == 200
    found: dict[str, str] = json.loads(response.context["popup_response_data"])
    return found


def _save_in_small_window(client: Client, url: str, typed: dict[str, object]) -> Any:
    return client.post(f"{url}?_popup=1", {**_read(client.get(url)).data, **typed, "_popup": "1"})


@pytest.mark.django_db
def test_the_small_window_hands_the_name_back_to_the_box(owner: Client) -> None:
    add = reverse("admin:people_person_add")
    typed: dict[str, object] = {"name": "Người mới", "role": "creator"}
    added = _handed(_save_in_small_window(owner, add, typed))
    assert added["obj"] == "Người mới"

    change = reverse("admin:people_person_change", args=[added["value"]])
    assert _handed(_save_in_small_window(owner, change, {}))["obj"] == "Người mới"

    # The page of a person has no box for the name; that of a place has.
    change = reverse("admin:location_place_change", args=[make_place("Chỗ A").pk])
    assert _handed(_save_in_small_window(owner, change, {"name": "Chỗ B"}))["obj"] == "Chỗ B"


@pytest.mark.django_db
def test_the_small_window_hands_back_no_name_of_an_nsfw_record(owner: Client) -> None:
    """The box may be on a page made without the PIN, which nothing clears at "Đóng NSFW"."""
    name = f"Tên kín {CANARY}"
    add = reverse("admin:people_person_add")
    marked = reverse("admin:people_person_change", args=[make_person(name).pk])
    shelf = make_collection("Bộ thường")  # its page has a box for the name
    renamed = reverse("admin:collection_collection_change", args=[shelf.pk])
    cases: list[tuple[str, dict[str, object], str]] = [
        (add, {"name": name, "role": "creator", "nsfw": "on"}, "người"),
        (marked, {"nsfw": "on"}, "người"),
        (renamed, {"name": name, "nsfw": "on"}, "bộ sưu tập"),
    ]
    for url, typed, kind in cases:
        response = _save_in_small_window(owner, url, typed)
        assert _handed(response)["obj"] == kind, url
        assert CANARY not in response.content.decode(), url
    assert EntryName.objects.filter(text=name, entry__nsfw=True).count() == 3


@pytest.mark.django_db
def test_deleting_an_entry_in_the_small_window_closes_it(owner: Client) -> None:
    person = make_person("Người A")
    url = reverse("admin:people_person_delete", args=[person.pk]) + "?_popup=1"
    asked = _hidden_boxes(owner.get(url))
    assert asked["_popup"] == ["1"]
    response = owner.post(url, asked)
    assert _handed(response) == {"action": "delete", "value": str(person.pk)}
    assert Person.objects.get(pk=person.pk).deleted_at is not None


# --- NSFW --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_pages_of_an_nsfw_story_name_it_only_with_the_pin(owner: Client) -> None:
    name = f"Truyện kín {CANARY}"
    walk, story = _Walk(owner, "fiction.fiction"), make_fiction(name, nsfw=True)
    pages = [walk.url(page, story) for page in ("change", "history", "delete")]
    for url in pages:
        assert name in _text(owner.get(url)), url
    asked = owner.get(walk.url("delete", story))
    assert f"Bỏ truyện “{name}” vào Thùng rác?" in _text(asked)
    assert owner.post(walk.url("delete", story), _hidden_boxes(asked)).status_code == 302

    closed = owner.post("/privacy/lock/", follow=True)  # "Đóng NSFW", the message still unread

    assert CANARY not in closed.content.decode()
    for url in ["/admin/", walk.url("changelist"), *pages]:
        assert CANARY not in owner.get(url, follow=True).content.decode(), url


def _linked_to_nsfw() -> Iterator[tuple[str, Any]]:
    person = make_person(f"Người kín {CANARY}", nsfw=True)
    story = make_fiction("Truyện thường")
    people.add_credit(story.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.AUTHOR)
    yield "fiction.fiction", story
    yield "people.account", make_account("Tài khoản thường", person=person)


@pytest.mark.django_db
def test_a_normal_page_names_nothing_of_a_linked_nsfw_record(owner: Client) -> None:
    rows = list(_linked_to_nsfw())
    owner.post("/privacy/lock/")
    for label, row in rows:
        walk = _Walk(owner, label)
        answers = [owner.get(walk.url(page, row)) for page in ("change", "history", "delete")]
        for response in (*answers, walk.ask_several([row])):
            assert response.status_code == 200
            assert "thường" in _text(response)
            assert "kín" not in response.content.decode()
