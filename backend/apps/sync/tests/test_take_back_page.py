"""Taking an old version back through the page (docs/modules/sync.md → Taking an old version back
(S9b)): the two walk-throughs with laptop sync, every "No button, and why" row, PIN ending before
and after the write, kept vs reset choices, lost-link text, and no value in reports/logs/URLs."""

from __future__ import annotations

import html
import json
import logging
import re
import sys
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID

import pytest
from django.contrib.sessions.models import Session
from django.core.signals import got_request_exception
from django.db import DatabaseError, connection
from django.http import HttpRequest, HttpResponseBase
from django.test import Client
from django.views.debug import ExceptionReporter
from pytest_django.fixtures import Settings

from apps.collection import selectors as collection_reads
from apps.collection import services as collection
from apps.collection.tests.factories import make_collection, make_filled
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film import selectors as film_reads
from apps.film import services as film
from apps.film.tests.factories import make_film
from apps.finance import services as finance
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import book, make_category, make_wallet
from apps.people import services as people
from apps.people.models import CreditRole
from apps.people.tests.factories import make_account, make_person
from apps.sync import adapters, records, services
from apps.sync.models import Conflict, Machine
from apps.sync.services.open_backup import LastOpened
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.held import hold, record_of
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines, record_now, snapshot
from apps.sync.tests.test_open_backup import MODULE, FakeReader
from apps.users import selectors as user_selectors
from apps.users import services as user_services
from apps.vault import services as vault
from apps.vault.models import (
    ENTRY_ENTITY,
    TAG_ENTITY,
    Entry,
    EntryName,
    NameLanguage,
    SyncChange,
    SyncOperation,
)
from shared.plain_json import encode
from shared.privacy import PrivacyMode
from tests.helpers import PIN, lock_in_another_tab, make_owner_client, unlock

pytestmark = pytest.mark.django_db
PRIVATE = PrivacyMode.PRIVATE
CANARY = "CANARY-PRIVATE"
LATER = T0 + timedelta(days=1)
AT, STAMP = datetime(2026, 12, 20, 1, 15, 32, tzinfo=UTC), "20261220-081532"
OLD = "/admin/sync/machine/old/"
LIST = f"{OLD}{STAMP}/"
PIN_PAGE = "/privacy/unlock/"
TAKE_BUTTON = 'value="Lấy lại"'


class Desktop:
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
    client = make_owner_client()
    unlock(client)
    return client


def _record(entity_id: UUID, entity: str = ENTRY_ENTITY) -> str:
    return f"{LIST}{entity}/{entity_id}/"


def _body(client: Client, url: str, form: dict[str, str] | None = None) -> str:
    response = client.get(url) if form is None else client.post(url, form)
    assert response.status_code == 200, url
    return response.content.decode()


def _words(body: str) -> str:
    [main] = re.findall(r'<main id="content-start".*?</main>', body, re.DOTALL)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", main)).split())


def _links(body: str) -> dict[str, str]:
    found = re.findall(r'<a [^>]*?href="([^"]*)"[^>]*>(.*?)</a>', body, re.DOTALL)
    return {" ".join(text.split()): html.unescape(address) for address, text in found}


def _buttons(page: str) -> dict[str, tuple[str, dict[str, str]]]:
    found: dict[str, tuple[str, dict[str, str]]] = {}
    chosen: dict[str, str] = {}
    labels: dict[str, dict[str, str]] = {}
    pattern = (
        r'<label><input type="radio" name="pick-([\w.]+)" value="(\w+)" form="pick-fields"'
        r"( checked)?> ([^<]*)</label>"
    )
    for choice, side, checked, text in re.findall(pattern, page):
        labels.setdefault(choice, {})[side] = text
        if checked:
            assert choice not in chosen
            chosen[choice] = side
    assert page.count('type="radio"') == sum(len(texts) for texts in labels.values())
    for choice, texts in labels.items():
        found[choice] = chosen[choice], texts
    return found


def _sides(page: str) -> dict[str, str]:
    return {choice: side for choice, (side, _) in _buttons(page).items()}


def _sent(page: str, *keep_here: str) -> dict[str, str]:
    """What the form posts: every choice as pre-selected on the page, with `keep_here` flipped
    to "Bây giờ" (`here`)."""
    [own] = re.findall(r'<form method="post" id="pick-fields".*?</form>', page, re.DOTALL)
    hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', own))
    sides = {**_sides(page), **dict.fromkeys(keep_here, "here")}
    return {**hidden, **{f"pick-{choice}": side for choice, side in sides.items()}}


def _assert_pin_page(response: HttpResponseBase, back_to: str) -> None:
    assert response.status_code == 302
    assert response["Location"] == f"{PIN_PAGE}?next={quote(back_to, safe='')}"


# --- 1. the two walk-throughs + laptop sync + unsent change ------------------------------------


@pytest.mark.django_db(transaction=True)
def test_walkthrough_film_review_and_names_syncs_to_laptop(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review overwritten, then names changed and added: keep "Tên" on Bây giờ, take back
    review, and the laptop applies it without a conflict."""
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    reader = FakeReader()
    monkeypatch.setattr(adapters, "backup_reader", reader)
    machines = TwoMachines(settings.DATA_DIR)

    movie = make_film("Phim bộ")
    vault.add_name(
        movie.pk, mode=PRIVATE, text="Tên phụ cũ", language=NameLanguage.VI, primary=False, now=T0
    )
    film.update_film(movie.pk, mode=PRIVATE, now=T0, changes={"review": "Cảm nhận cũ"})
    machines.sync_both()  # laptop has it too
    machines.on("desktop")

    # Desktop backs up.
    services.backup_now(now=AT)
    machine = Machine.objects.get()
    snap = [[*key, record] for *key, record in records.every_record()]
    reader.answer = json.dumps(
        {"machine": [machine.name, str(machine.machine_id)], "records": snap}, default=encode
    ).encode()

    # Overwrite review, rename film and add another alias, and sync to laptop.
    film.update_film(movie.pk, mode=PRIVATE, now=LATER, changes={"review": "Ghi đè nhầm"})
    vault.rename_entry(movie.pk, mode=PRIVATE, now=LATER, text="Phim bộ mới")
    vault.add_name(
        movie.pk, mode=PRIVATE, text="Tên thêm", language=NameLanguage.EN, primary=False, now=LATER
    )
    machines.sync_both()
    machines.on("desktop")
    rev_here = Entry.objects.get(pk=movie.pk).rev

    client = make_owner_client()
    unlock(client)
    url = _record(movie.pk)
    page = _body(client, url)
    assert _sides(page) == {"film.film.review": "there", "vault.entryname": "there"}
    assert "Dòng nào chọn “Bây giờ” thì giữ như đang có." in _words(page)
    # Backup column stands on the left, Bây giờ on the right.
    assert page.index("Cảm nhận cũ") < page.index("Ghi đè nhầm")

    answer = client.post(url, _sent(page, "vault.entryname"))
    assert answer.status_code == 302
    assert answer["Location"] == f"/admin/film/film/{movie.pk}/change/"
    done = _body(client, answer["Location"])
    assert "Đã lấy lại bản cũ." in _words(done)

    [change] = SyncChange.objects.filter(entity_id=movie.pk, sent_at__isnull=True)
    row = Entry.objects.get(pk=movie.pk)
    assert (change.base_rev, change.rev, change.operation) == (
        rev_here,
        row.rev,
        SyncOperation.UPSERT,
    )
    assert record_of(ENTRY_ENTITY, movie.pk)["module"]["row"]["review"] == "Cảm nhận cũ"
    names = list(EntryName.objects.filter(entry_id=movie.pk).values_list("text", flat=True))
    assert set(names) == {"Phim bộ mới", "Tên phụ cũ", "Tên thêm"}

    result = record_now(ENTRY_ENTITY, movie.pk)
    machines.sync_both()
    assert record_now(ENTRY_ENTITY, movie.pk) == result
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
def test_take_back_page_for_an_episode_restores_note_and_syncs(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """'Bản cũ' on a 'Tập' record shows film + season/episode, restores its note and syncs."""
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    reader = FakeReader()
    monkeypatch.setattr(adapters, "backup_reader", reader)
    machines = TwoMachines(settings.DATA_DIR)

    movie = make_film("Phim bộ")
    [ep] = film.add_episodes(movie.pk, mode=PRIVATE, season=1, first=3, last=3)
    film.update_episode(ep.pk, mode=PRIVATE, changes={"title": "Tập ba", "note": "Ghi chú cũ"})
    machines.sync_both()
    machines.on("desktop")

    services.backup_now(now=AT)
    machine = Machine.objects.get()
    snap = [[*key, record] for *key, record in records.every_record()]
    reader.answer = json.dumps(
        {"machine": [machine.name, str(machine.machine_id)], "records": snap}, default=encode
    ).encode()

    film.update_episode(ep.pk, mode=PRIVATE, changes={"note": "Ghi chú sai"})
    machines.sync_both()
    machines.on("desktop")

    client = make_owner_client()
    unlock(client)
    url = _record(ep.pk, entity="film.episode")
    page = _body(client, url)
    assert "Phim bộ \u2013 Mùa 1 tập 3" in page
    assert _sides(page) == {"film.episode.marked": "there"}

    answer = client.post(url, _sent(page))
    assert answer.status_code == 302
    assert answer["Location"] == f"/admin/film/episode/{ep.pk}/change/"
    done = _body(client, answer["Location"])
    assert "Đã lấy lại bản cũ." in _words(done)
    assert film_reads.get_episode(ep.pk, mode=PRIVATE).note == "Ghi chú cũ"

    machines.sync_both()
    machines.on("laptop")
    assert film_reads.get_episode(ep.pk, mode=PRIVATE).note == "Ghi chú cũ"
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
def test_walkthrough_trashed_story_and_unsent_change_sync_without_conflict(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thrown away by mistake and changed before that, with changes not sent yet: taking back
    restores old content out of the trash, and the laptop applies cleanly."""
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    reader = FakeReader()
    monkeypatch.setattr(adapters, "backup_reader", reader)
    machines = TwoMachines(settings.DATA_DIR)

    story = make_fiction("Mèo")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Bản gốc"})
    machines.sync_both()
    machines.on("desktop")

    services.backup_now(now=AT)
    machine = Machine.objects.get()
    snap = [[*key, record] for *key, record in records.every_record()]
    reader.answer = json.dumps(
        {"machine": [machine.name, str(machine.machine_id)], "records": snap}, default=encode
    ).encode()

    # Edited and trashed locally, NOT pushed yet!
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Sửa nhầm"})
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    rev_before = Entry.objects.get(pk=story.pk).rev
    assert SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).count() >= 2

    client = make_owner_client()
    unlock(client)
    url = _record(story.pk)
    page = _body(client, url)
    assert "Lấy lại thì mục này ra khỏi thùng rác." in _words(page)
    assert TAKE_BUTTON in page

    answer = client.post(url, _sent(page))
    assert answer.status_code == 302
    assert answer["Location"] == f"/admin/fiction/fiction/{story.pk}/change/"
    assert "Đã lấy lại bản cũ." in _words(_body(client, answer["Location"]))

    row = Entry.objects.get(pk=story.pk)
    assert row.deleted_at is None
    assert record_of(ENTRY_ENTITY, story.pk)["module"]["row"]["review"] == "Bản gốc"
    latest = SyncChange.objects.filter(entity_id=story.pk).order_by("-id").first()
    assert latest is not None
    assert (latest.base_rev, latest.rev) == (rev_before, row.rev)

    result = record_now(ENTRY_ENTITY, story.pk)
    machines.sync_both()
    assert record_now(ENTRY_ENTITY, story.pk) == result
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_record_without_own_page_redirects_back_to_this_page(
    desktop: Desktop, owner: Client
) -> None:
    shelf, story = make_collection("Kệ"), make_fiction("Mèo")
    item = collection.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk, note="Cũ")
    desktop.back_up()
    collection.update_item(item.pk, mode=PRIVATE, changes={"note": "Mới"})
    url = _record(item.pk, "collection.collectionitem")
    page = _body(owner, url)
    answer = owner.post(url, _sent(page))
    assert (answer.status_code, answer["Location"]) == (302, url)
    assert "Đã lấy lại bản cũ." in _words(_body(owner, url))


# --- 5. each row of "No button, and why" -------------------------------------------------------


def test_each_why_not_row_shows_its_text_no_button_and_post_writes_nothing(
    desktop: Desktop, owner: Client
) -> None:
    # 1. Open conflict
    conflicted = make_fiction("Xung đột")
    update_fiction(conflicted.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})
    # 2. Hidden then, not now: entry
    nsfw_entry = make_fiction(f"Ẩn {CANARY}", nsfw=True)
    update_fiction(nsfw_entry.pk, mode=PRIVATE, now=T0, changes={"review": f"Cũ {CANARY}"})
    # 3. Hidden then, not now: entry in trash
    nsfw_trash = make_fiction(f"Ẩn rác {CANARY}", nsfw=True)
    # 4. Hidden then, not now: linked record (credit)
    movie = make_film(f"Phim ẩn {CANARY}", nsfw=True)
    credit = people.add_credit(
        movie.pk,
        mode=PRIVATE,
        person_id=make_person("Diễn viên").pk,
        role=CreditRole.ACTOR,
        character=f"Cũ {CANARY}",
    )
    # 5. Tag only on NSFW entry
    group = vault.create_group(mode=PRIVATE, name=f"Nhóm ẩn {CANARY}")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name=f"Tag ẩn {CANARY}")
    vault.tag_entry(nsfw_entry.pk, tag.pk, mode=PRIVATE, now=T0)
    # 6. Only mark differs (normal -> NSFW), not in trash
    mark_only = make_fiction("Đổi dấu", nsfw=False)

    desktop.back_up()

    update_fiction(conflicted.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    rec = record_of(ENTRY_ENTITY, conflicted.pk)
    rec["entry"]["rating"] = 9
    conflict = hold(ENTRY_ENTITY, conflicted.pk, rec)

    vault.set_nsfw(nsfw_entry.pk, mode=PRIVATE, nsfw=False, now=LATER)
    update_fiction(nsfw_entry.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})

    vault.set_nsfw(nsfw_trash.pk, mode=PRIVATE, nsfw=False, now=LATER)
    vault.trash_entry(nsfw_trash.pk, mode=PRIVATE, now=LATER)

    vault.set_nsfw(movie.pk, mode=PRIVATE, nsfw=False, now=LATER)
    people.update_credit(credit.pk, mode=PRIVATE, changes={"character": "Mới"})

    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag mới")

    vault.set_nsfw(mark_only.pk, mode=PRIVATE, nsfw=True, now=LATER)

    cases = [
        (
            ENTRY_ENTITY,
            conflicted.pk,
            "Mục này đang có xung đột chờ bạn chọn. Giải quyết xung đột đó trước rồi hãy lấy lại.",
            f"/admin/sync/conflict/{conflict.pk}/change/",
        ),
        (
            ENTRY_ENTITY,
            nsfw_entry.pk,
            "Khi đó mục này là NSFW, bây giờ thì không. "
            "Đánh dấu NSFW cho nó trước rồi hãy lấy lại.",
            None,
        ),
        (
            ENTRY_ENTITY,
            nsfw_trash.pk,
            "Khi đó mục này là NSFW, bây giờ thì không. "
            "Lấy nó ra khỏi thùng rác và đánh dấu NSFW trước rồi hãy lấy lại.",
            None,
        ),
        (
            "people.credit",
            credit.pk,
            "Khi đó nó thuộc về một mục NSFW, bây giờ thì không. "
            "Đánh dấu NSFW cho mục đó trước rồi hãy lấy lại.",
            None,
        ),
        (
            TAG_ENTITY,
            tag.pk,
            "Khi đó tên này chỉ dùng cho mục NSFW nên không lấy lại ở đây được. "
            "Muốn dùng lại thì tự đổi tên.",
            None,
        ),
        (
            ENTRY_ENTITY,
            mark_only.pk,
            "Không có gì để lấy lại.",
            None,
        ),
    ]
    for entity, pk, text, conflict_link in cases:
        url = _record(pk, entity)
        page = _body(owner, url)
        assert text in _words(page), url
        assert TAKE_BUTTON not in page, url
        assert _buttons(page) == {}, url
        if conflict_link is not None:
            assert _links(page)["Mở xung đột"] == conflict_link
        if pk == mark_only.pk:
            assert "NSFW (khác) (giữ như bây giờ)" in _words(page)

        current = records.current_record(entity, pk)
        assert current is not None
        rev = records.record_rev(current)
        assert rev is not None
        nsfw_flag = "1" if ("entry" in current and current["entry"]["nsfw"]) else ""
        before = snapshot(), SyncChange.objects.count()
        posted = _body(owner, url, {"here_rev": str(rev), "here_nsfw": nsfw_flag})
        assert text in _words(posted), url
        assert TAKE_BUTTON not in posted, url
        assert (snapshot(), SyncChange.objects.count()) == before, url


# --- 7 & 8. PIN without it, ended before write, and lock after save worked ---------------------


def test_post_without_pin_leads_to_pin_page_and_reads_nothing(desktop: Desktop) -> None:
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    desktop.back_up()
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    client = make_owner_client()  # no PIN
    before = snapshot(), SyncChange.objects.count()
    url = _record(story.pk)
    _assert_pin_page(client.post(url, {"here_rev": str(story.rev)}), url)
    assert desktop.reader.given == []
    assert (snapshot(), SyncChange.objects.count()) == before


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


@pytest.mark.parametrize("how", ["lock", "idle"])
def test_pin_ended_between_page_and_write_writes_nothing_and_shows_pin_page(
    desktop: Desktop, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    clock = _Clock(NOW)
    monkeypatch.setattr(user_services, "clock", clock)
    client = make_owner_client()
    unlock(client)

    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": f"Cũ {CANARY}"})
    desktop.back_up()
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})

    url = _record(story.pk)
    sent = _sent(_body(client, url))
    old_key = client.session.session_key
    before = snapshot(), SyncChange.objects.count()

    # Expire or lock while `open_backup` runs on the POST (before `take_back` commits).
    monkeypatch.setattr(MODULE, "last_opened", LastOpened(waits_for=timedelta(seconds=0.05)))

    def end_pin() -> None:
        if how == "lock":
            other = Client()
            other.cookies["sessionid"] = str(old_key)
            assert other.post("/privacy/lock/").status_code == 302
        else:
            clock.current += user_selectors.IDLE_TIMEOUT

    desktop.reader.meanwhile = end_pin
    response = client.post(url, sent)
    _assert_pin_page(response, url)
    assert (snapshot(), SyncChange.objects.count()) == before
    if how == "lock":
        assert not Session.objects.filter(session_key=old_key).exists()


def test_lock_in_another_tab_after_save_worked_leads_back_and_saves_once(
    desktop: Desktop, owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    shelf, story = make_collection("Kệ"), make_fiction("Mèo")
    item = collection.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk, note="Cũ")
    desktop.back_up()
    collection.update_item(item.pk, mode=PRIVATE, changes={"note": "Mới"})

    url = _record(item.pk, "collection.collectionitem")
    sent = _sent(_body(owner, url))
    count_before = SyncChange.objects.filter(entity_id=item.pk).count()

    real_take_back = services.take_back

    def take_then_lock(*args: Any, **kwargs: Any) -> str:
        result = real_take_back(*args, **kwargs)
        lock_in_another_tab(owner)
        return result

    monkeypatch.setattr(services, "take_back", take_then_lock)
    response = owner.post(url, sent)
    _assert_pin_page(response, url)
    assert SyncChange.objects.filter(entity_id=item.pk).count() == count_before + 1
    assert record_of("collection.collectionitem", item.pk)["row"]["note"] == "Cũ"

    # Entering the PIN leads back to this page with a GET, never saving a second time.
    reopened = owner.post(PIN_PAGE, {"pin": PIN, "next": url}, follow=True)
    assert reopened.redirect_chain == [(url, 302)]
    assert SyncChange.objects.filter(entity_id=item.pk).count() == count_before + 1


# --- 9 & 11. lost links on page, choices kept after refusal, reset after stale -----------------


def test_lost_link_shows_marker_and_sentence_and_refusal_keeps_choices(
    desktop: Desktop, owner: Client
) -> None:
    old_plat = people.create_platform(name="Mạng mất")
    new_plat = people.create_platform(name="Mạng mới")
    account = make_account("Kênh", platform=old_plat, handle="@cu")
    people.update_account(account.pk, mode=PRIVATE, now=T0, changes={"note": "Cũ"})
    desktop.back_up()
    people.update_account(
        account.pk, mode=PRIVATE, now=LATER, changes={"platform": new_plat.pk, "note": "Mới"}
    )
    vault.delete_record(old_plat)

    url = _record(account.pk)
    page = _body(owner, url)
    words = _words(page)
    assert "Mạng mất (đã mất)" in words
    assert "Những gì ghi “(đã mất)” không lấy lại được: chỗ đó sẽ để trống." in words

    # Keep note on Bây giờ, try to take back platform (refused): choices stay as posted!
    sent = _sent(page, "people.account.note")
    refused = _body(owner, url, sent)
    assert (
        "Chưa lấy lại được: bản cũ cần một mục không còn trên máy này. "
        "Chọn “Bây giờ” ở dòng có “(đã mất)”."
    ) in _words(refused)
    assert _sides(refused)["people.account.note"] == "here"
    assert _sides(refused)["people.account.platform_id"] == "there"


def test_every_row_on_now_is_refused_and_keeps_choices(desktop: Desktop, owner: Client) -> None:
    story = make_fiction("Mèo")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})
    desktop.back_up()
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    vault.set_rating(story.pk, mode=PRIVATE, rating=9, now=LATER)

    url = _record(story.pk)
    page = _body(owner, url)
    before = snapshot(), SyncChange.objects.count()
    refused = _body(owner, url, _sent(page, "fiction.fiction.review", "vault.entry.rating"))
    assert "Mọi dòng đang chọn “Bây giờ” nên không có gì để lấy lại." in _words(refused)
    assert _sides(refused) == {"fiction.fiction.review": "here", "vault.entry.rating": "here"}
    assert (snapshot(), SyncChange.objects.count()) == before


def test_after_stale_page_choices_start_again_and_purged_shows_gone_page(
    desktop: Desktop, owner: Client
) -> None:
    story = make_fiction("Mèo")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cũ"})
    desktop.back_up()
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})
    vault.set_rating(story.pk, mode=PRIVATE, rating=9, now=LATER)

    url = _record(story.pk)
    sent = _sent(_body(owner, url), "vault.entry.rating")
    vault.set_favorite(story.pk, mode=PRIVATE, favorite=True, now=LATER)

    stale = _body(owner, url, sent)
    assert "Mục này vừa thay đổi. Xem lại rồi bấm lại." in _words(stale)
    # Choices reset to the backup side.
    assert set(_sides(stale).values()) == {"there"}

    # Purged meanwhile: shows the gone page.
    fresh = _sent(stale)
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    vault.purge_entry(story.pk, mode=PRIVATE)
    gone = _body(owner, url, fresh)
    assert "Mục này không còn trên máy này." in _words(gone)
    assert TAKE_BUTTON not in gone


@pytest.mark.parametrize(
    ("of_rule", "of_entry"), [(True, False), (False, True), (True, True), (False, False)]
)
def test_the_page_says_what_becomes_of_a_lost_tag_of_a_rule_and_of_an_entry(
    desktop: Desktop, owner: Client, of_rule: bool, of_entry: bool
) -> None:
    """One tag, in the conditions of a collection, on the collection itself, or both: the entry
    goes without it, the conditions keep it and the collection is empty."""
    group = vault.create_group(mode=PRIVATE, name="Nhóm")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Buồn")
    make_fiction("Truyện")
    unwanted = [str(tag.pk)] if of_rule else []
    row = make_filled({"kinds": ["fiction.fiction"], "without_tags": unwanted})
    if of_entry:
        vault.tag_entry(row.pk, tag.pk, mode=PRIVATE, now=T0)
    desktop.back_up()
    vault.delete_tag(tag.pk, mode=PRIVATE)
    collection.update_collection(
        row.pk, mode=PRIVATE, now=LATER, changes={"rule": {"favorite": True}}
    )

    url = _record(row.pk)
    page = _body(owner, url)
    words = _words(page)
    assert ("Tag: Buồn (đã mất)" in words) is of_entry
    assert ("không có: Buồn (đã mất)" in words) is of_rule
    left_empty = "Những gì ghi “(đã mất)” không lấy lại được: chỗ đó sẽ để trống."
    assert (left_empty in words) is of_entry
    rule_needs_it = (
        "Điều kiện cũ cần một tag đã mất: "
        "lấy lại thì bộ này trống cho tới khi bạn sửa điều kiện."
    )  # fmt: skip
    assert (rule_needs_it in words) is of_rule

    assert owner.post(url, _sent(page)).status_code == 302
    assert len(collection_reads.list_items(row.pk, mode=PRIVATE)) == (0 if of_rule else 1)


def test_holder_purged_after_page_opened_shows_stale_then_lost_link_notice(
    desktop: Desktop, owner: Client
) -> None:
    holder_a = make_person("Chủ A")
    holder_b = make_person("Chủ B")
    account = make_account("Kênh đổi chủ", person=holder_a)
    desktop.back_up()
    people.update_account(account.pk, mode=PRIVATE, now=LATER, changes={"person": holder_b.pk})

    url = _record(account.pk)
    opened = _body(owner, url)
    assert "(đã mất)" not in _words(opened)
    sent = _sent(opened)

    # Holder A is purged after the page opened; account's rev does not change.
    vault.trash_entry(holder_a.pk, mode=PRIVATE, now=LATER)
    vault.purge_entry(holder_a.pk, mode=PRIVATE)
    before = snapshot(), SyncChange.objects.count()

    refused = _body(owner, url, sent)
    words = _words(refused)
    assert "Mục này vừa thay đổi. Xem lại rồi bấm lại." in words
    assert "Chủ A (đã mất)" in words
    assert "Những gì ghi “(đã mất)” không lấy lại được: chỗ đó sẽ để trống." in words
    assert (snapshot(), SyncChange.objects.count()) == before
    assert record_of(ENTRY_ENTITY, account.pk)["module"]["row"]["holder_id"] == holder_b.pk

    # A malformed `here_lost` value is also treated as a stale page and writes nothing.
    bad = {**_sent(refused), "here_lost": "not-a-uuid"}
    bad_page = _body(owner, url, bad)
    assert "Mục này vừa thay đổi. Xem lại rồi bấm lại." in _words(bad_page)
    assert (snapshot(), SyncChange.objects.count()) == before

    # Submitting the refreshed page succeeds and empties the holder.
    saved = owner.post(url, _sent(refused))
    assert saved.status_code == 302
    assert record_of(ENTRY_ENTITY, account.pk)["module"]["row"]["holder_id"] is None


# --- 12. error reports, messages, addresses and logs hold no value -----------------------------


@pytest.fixture
def reports() -> Iterator[list[str]]:
    found: list[str] = []

    def write(request: HttpRequest, **kwargs: Any) -> None:
        found.append(ExceptionReporter(request, *sys.exc_info()).get_traceback_html())

    got_request_exception.connect(write)
    yield found
    got_request_exception.disconnect(write)


def test_error_report_messages_addresses_and_logs_hold_no_value(
    desktop: Desktop,
    owner: Client,
    reports: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    wallet = make_wallet(f"Ví {CANARY}", opened_on=date(2026, 12, 10))
    story = make_fiction(f"Mèo {CANARY}", nsfw=True)
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": f"Cũ {CANARY}"})
    desktop.back_up()
    finance.update_wallet(
        wallet.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"opened_on": date(2026, 12, 1)}
    )
    book(wallet, make_category("Ăn"), "10000", occurred_on=date(2026, 12, 5))
    update_fiction(story.pk, mode=PRIVATE, now=LATER, changes={"review": "Mới"})

    with caplog.at_level(logging.DEBUG):
        # Refusal page + inputs + links hold no secret outside the shown table cells.
        w_url = _record(wallet.pk)
        w_page = _body(owner, w_url)
        refused = _body(owner, w_url, _sent(w_page))
        assert f"Chưa lấy lại được: {finance.WalletStartAfterEntries.public_message}" in _words(
            refused
        )
        for address in re.findall(r'(?:href|action|src)="([^"]*)"', refused):
            assert CANARY not in address
        for inp in re.findall(r"<input[^>]*>", refused):
            assert CANARY not in inp

        # A write that fails on the DB: Django's error report hides both versions.
        s_url = _record(story.pk)
        s_sent = _sent(_body(owner, s_url))

        def fail(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
            if sql.startswith('UPDATE "fiction_fiction"'):
                raise DatabaseError("no write")
            return execute(sql, params, many, context)

        owner.raise_request_exception = False
        with connection.execute_wrapper(fail):
            assert owner.post(s_url, s_sent).status_code == 500
        [report] = reports
        assert "take_back" in report
        assert CANARY not in report

        # Successful take-back: redirect address and logs hold no value.
        owner.raise_request_exception = True
        saved = owner.post(s_url, s_sent)
        assert saved.status_code == 302
        assert CANARY not in saved["Location"]

    assert CANARY not in caplog.text
