"""The conflict page with a side for each field (docs/modules/sync.md → Choosing per field): what is
chosen already, its texts, what comes back after a refusal, and that no value leaves the page. What
a choice writes: `test_pick_fields`; which conflicts need the PIN: `test_public_sync`."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.signals import got_request_exception
from django.db import DatabaseError, connection
from django.http import HttpRequest
from django.test import Client
from django.views.debug import ExceptionReporter

from apps.collection.services import add_item
from apps.collection.tests.factories import leftover_item, make_collection
from apps.fiction.tests.factories import T0, make_fiction
from apps.finance import services as finance
from apps.finance.tests.factories import book, make_category, make_wallet
from apps.people.models import FollowStatus
from apps.people.services import add_decision
from apps.people.tests.factories import make_account
from apps.sync import services
from apps.sync.models import Conflict, ConflictClosed
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.held import (
    MARK,
    MOMENT,
    PRIVATE,
    PUBLIC,
    detail_of,
    form,
    hold,
    picks,
    record_of,
)
from apps.sync.tests.laptop import NOW, SECRET, snapshot
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, TagGroup
from shared.ids import new_id
from tests.helpers import PIN, assert_pin_page, make_owner_client, unlock

pytestmark = pytest.mark.django_db
CANARY = "CANARY-PRIVATE"
QUEUE = "/admin/sync/conflict/"
RATING = "vault.entry.rating"
REVIEW = "fiction.fiction.review"
WALLET = "finance.wallet.currency_id"
INTRO = (
    "Mỗi chỗ khác nhau đã chọn sẵn bản của máy này. Đổi chỗ nào bạn muốn rồi bấm “Lưu lựa chọn”."
)
MARK_INTRO = "Riêng dấu NSFW chọn sẵn “Có”."
# After a refusal.
PICKED_INTRO = "Đây là các lựa chọn vừa rồi của bạn. Đổi chỗ cần sửa rồi bấm “Lưu lựa chọn”."
ONLY_THE_MOMENT = "Hai bản chỉ khác thời điểm sửa. Bấm “Giữ bản máy này” để đóng xung đột."
SAVE = 'value="Lưu lựa chọn"'


@pytest.fixture(autouse=True)
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _story(*, here_nsfw: bool = True, there_nsfw: bool = True) -> tuple[Entry, Conflict]:
    story = make_fiction(f"Mèo {CANARY}", nsfw=here_nsfw)
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"] |= {"rating": 8, "nsfw": there_nsfw, "updated_at": NOW}
    record["module"]["row"]["review"] = f"Kia {CANARY}"
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    return story, hold(ENTRY_ENTITY, story.pk, record)


def _address(conflict: Conflict) -> str:
    return f"{QUEUE}{conflict.pk}/change/"


def _page(client: Client, address: str) -> str:
    response = client.get(address)
    assert response.status_code == 200
    return response.content.decode()


def _buttons(page: str) -> dict[str, tuple[str, dict[str, str]]]:
    """Of each choice, the side that is chosen and the texts of both."""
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


# --- the page ----------------------------------------------------------------------------------


def test_each_row_that_differs_has_this_machines_side_chosen(owner: Client) -> None:
    _, conflict = _story()
    page = _page(owner, _address(conflict))
    assert _buttons(page) == {
        RATING: ("here", {"here": "2", "there": "8"}),
        REVIEW: ("here", {"here": "—", "there": f"Kia {CANARY}"}),
    }
    assert INTRO in page
    assert MARK_INTRO not in page
    assert ONLY_THE_MOMENT not in page
    order = [page.index(text) for text in (SAVE, "Giữ bản máy này", "Lấy bản máy kia")]
    assert order == sorted(order)
    # The form stands after admin's own: forms cannot be nested, so the buttons name it.
    admin_form = page.index('id="conflict_form"')
    assert page.index('<form method="post" id="pick-fields"') > page.index("</form>", admin_form)


@pytest.mark.parametrize("here", [True, False])
def test_the_side_that_says_nsfw_is_chosen_already(owner: Client, here: bool) -> None:
    _, conflict = _story(here_nsfw=here, there_nsfw=not here)
    page = _page(owner, _address(conflict))
    side = "here" if here else "there"
    assert _buttons(page)[MARK][0] == side
    assert _buttons(page)[MARK][1][side] == "Có"
    assert _sides(page)[RATING] == "here"
    assert f"{INTRO} {MARK_INTRO}" in " ".join(page.split())


def test_fields_that_go_together_have_one_pair_of_buttons(owner: Client) -> None:
    entry = book(make_wallet(), make_category(), "45000", occurred_on=date(2026, 12, 13))
    record = record_of("finance.ledgerentry", entry.pk)
    record["row"] |= {"amount": 46_000, "wallet_id": make_wallet("Ví hai").pk}
    page = _page(owner, _address(hold("finance.ledgerentry", entry.pk, record)))
    assert set(_buttons(page)) == {"finance.ledgerentry.flow"}
    assert _buttons(page)["finance.ledgerentry.flow"][1]["there"] == "46000 VND"
    assert "<td>Ví (chọn cùng “Số tiền”)</td><td>Ví thử mẫu</td><td>Ví hai mẫu</td>" in page


def test_when_only_the_moment_differs_there_is_nothing_to_choose(owner: Client) -> None:
    story = make_fiction()
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"]["updated_at"] = NOW
    page = _page(owner, _address(hold(ENTRY_ENTITY, story.pk, record)))
    assert ONLY_THE_MOMENT in page
    assert SAVE not in page
    assert INTRO not in page
    assert _buttons(page) == {}
    assert MOMENT not in page
    assert "Giữ bản máy này" in page


@pytest.mark.parametrize("which", ["deleted there", "not here", "closed"])
def test_a_one_sided_or_closed_conflict_offers_no_choice(owner: Client, which: str) -> None:
    story, conflict = _story()
    if which == "deleted there":
        conflict.delete()
        conflict = hold(ENTRY_ENTITY, story.pk, None)
    elif which == "not here":
        Entry.objects.filter(pk=story.pk).delete()
    else:
        Conflict.objects.update(closed_at=NOW, closed_how=ConflictClosed.KEPT_HERE)
    page = _page(owner, _address(conflict))
    assert _buttons(page) == {}
    for text in (SAVE, INTRO, ONLY_THE_MOMENT, "chọn cùng"):
        assert text not in page


# --- saving ------------------------------------------------------------------------------------


def test_saving_says_so_with_what_the_mark_did(owner: Client) -> None:
    story, conflict = _story(here_nsfw=False)
    add_item(make_collection().pk, mode=PUBLIC, entry_id=story.pk)
    saved = owner.post(f"{QUEUE}{conflict.pk}/fields/", form(conflict, MARK), follow=True)
    assert saved.redirect_chain == [(QUEUE, 302)]
    body = saved.content.decode()
    assert "Đã lưu lựa chọn. Đã lấy mục này khỏi 1 bộ sưu tập." in body
    assert CANARY not in body
    row = Entry.objects.get(pk=story.pk)
    assert (row.nsfw, row.rating) == (True, 2)
    conflict.refresh_from_db()
    assert conflict.closed_how == ConflictClosed.CHOSEN_BY_FIELD


@pytest.mark.parametrize(
    ("side", "said"), [("here", "Đã giữ bản máy này."), ("there", "Đã lấy bản máy kia.")]
)
def test_one_machine_for_every_field_says_what_its_button_says(
    owner: Client, side: str, said: str
) -> None:
    _, conflict = _story()
    chosen = picks(conflict) if side == "there" else {}
    saved = owner.post(f"{QUEUE}{conflict.pk}/fields/", form(conflict, *chosen), follow=True)
    assert said in saved.content.decode()


def test_a_normal_conflict_is_settled_by_field_without_the_pin() -> None:
    story = make_fiction("Truyện thường")
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"] |= {"rating": 8, "favorite": True}
    conflict = hold(ENTRY_ENTITY, story.pk, record)
    client = make_owner_client()
    page = _page(client, _address(conflict))
    assert set(_sides(page)) == {RATING, "vault.entry.favorite"}
    saved = client.post(
        f"{QUEUE}{conflict.pk}/fields/", form(conflict, RATING, mode=PUBLIC), follow=True
    )
    assert "Đã lưu lựa chọn." in saved.content.decode()
    row = Entry.objects.get(pk=story.pk)
    assert (row.rating, row.favorite) == (8, False)


def _refused_wallet() -> Conflict:
    """The first day from the laptop is after an entry here."""
    wallet = make_wallet(opened_on=date(2026, 12, 1))
    book(wallet, make_category(), "45000", occurred_on=date(2026, 12, 5))
    record = record_of(ENTRY_ENTITY, wallet.pk)
    record["module"]["row"] |= {"opened_on": date(2026, 12, 9), "note": f"Kia {CANARY}"}
    record["entry"]["rating"] = 8
    return hold(ENTRY_ENTITY, wallet.pk, record)


def test_after_a_refusal_the_choices_are_the_owners(owner: Client) -> None:
    conflict = _refused_wallet()
    before = snapshot(), SyncChange.objects.count()
    answer = owner.post(f"{QUEUE}{conflict.pk}/fields/", form(conflict, WALLET, RATING))
    assert answer.status_code == 302
    parts = urlsplit(answer["Location"])
    assert parts.path == _address(conflict)
    assert parse_qs(parts.query) == {"picked": ["1"], "there": [WALLET, RATING]}
    page = _page(owner, answer["Location"])
    assert f"Chưa lưu được: {finance.WalletStartAfterEntries.public_message}" in page
    assert _sides(page) == {WALLET: "there", RATING: "there", "finance.wallet.note": "here"}
    assert PICKED_INTRO in page
    assert INTRO not in page
    assert (snapshot(), SyncChange.objects.count()) == before


def test_the_address_says_every_side_after_a_refusal(owner: Client) -> None:
    """The mark too: the owner had picked the side without it. Names it does not know are left
    out of the page."""
    _, conflict = _story(here_nsfw=False)
    page = _page(owner, f"{_address(conflict)}?picked=1&there={RATING}&there=unknown.name")
    assert _sides(page) == {RATING: "there", REVIEW: "here", MARK: "here"}
    assert "unknown.name" not in page.split("<table>", 1)[1]
    assert PICKED_INTRO in page
    assert INTRO not in page
    assert MARK_INTRO not in page  # "Không" is chosen
    without = _page(owner, f"{_address(conflict)}?there={RATING}")
    assert _sides(without) == {RATING: "here", REVIEW: "here", MARK: "there"}
    assert f"{INTRO} {MARK_INTRO}" in " ".join(without.split())
    assert PICKED_INTRO not in without


@pytest.mark.parametrize("spoil", ["rev", "no rev", "side", "missing", "too many"])
def test_after_a_stale_page_the_choices_start_again(owner: Client, spoil: str) -> None:
    story, conflict = _story()
    sent = form(conflict, RATING)
    match spoil:
        case "rev":
            vault.set_favorite(story.pk, mode=PRIVATE, favorite=True, now=T0)
        case "no rev":
            sent["there_rev"] = ""
        case "side":
            sent[f"pick-{REVIEW}"] = "both"
        case "missing":
            del sent[f"pick-{REVIEW}"]
        case _:
            sent[f"pick-{MOMENT}"] = "here"
    before = snapshot(), SyncChange.objects.count()
    answer = owner.post(f"{QUEUE}{conflict.pk}/fields/", sent)
    assert (answer.status_code, answer["Location"]) == (302, _address(conflict))
    page = _page(owner, answer["Location"])
    assert services.ConflictStale.public_message in page
    assert _sides(page)[RATING] == "here"
    assert (snapshot(), SyncChange.objects.count()) == before


def test_only_a_post_settles(owner: Client) -> None:
    _, conflict = _story()
    assert owner.get(f"{QUEUE}{conflict.pk}/fields/").status_code == 405


# --- a page made in one mode and saved in the other -----------------------------------------------

GROUP = "vault.taggroup"
CLOSED = "Phần NSFW đã đóng trước khi lưu, nên chưa lưu gì. Nhập PIN rồi làm lại."


def _group_that_only_the_pin_refuses() -> tuple[TagGroup, Conflict]:
    """Made "chỉ chọn một" on the laptop; here only an NSFW story has two of its tags."""
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    hidden = make_fiction(f"Truyện {CANARY}", nsfw=True)
    for name in ("Vui", "Buồn"):
        tag = vault.create_tag(group.pk, mode=PRIVATE, name=name)
        for story in (make_fiction(f"Truyện {name}"), hidden):
            vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    record = record_of(GROUP, group.pk)
    record["row"] |= {"single_choice": True, "position": group.position + 1}
    return group, hold(GROUP, group.pk, record)


def _sent(page: str, *there: str) -> dict[str, str]:
    """What the browser sends from the form as the page has it, with those choices changed."""
    [own] = re.findall(r'<form method="post" id="pick-fields".*?</form>', page, re.DOTALL)
    hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', own))
    sides = {**_sides(page), **dict.fromkeys(there, "there")}
    return {**hidden, **{f"pick-{choice}": side for choice, side in sides.items()}}


def _lock(client: Client) -> None:
    assert client.post("/privacy/lock/").status_code == 302


def test_a_page_made_with_the_pin_saves_nothing_after_it_ended(owner: Client) -> None:
    group, conflict = _group_that_only_the_pin_refuses()
    sent = _sent(_page(owner, _address(conflict)), f"{GROUP}.single_choice")
    _lock(owner)
    before = snapshot(), SyncChange.objects.count()

    refused = owner.post(f"{QUEUE}{conflict.pk}/fields/", sent)

    assert_pin_page(refused, back_to=_address(conflict))
    assert (snapshot(), SyncChange.objects.count()) == before
    conflict.refresh_from_db()
    assert conflict.closed_at is None
    assert CLOSED in _page(owner, refused["Location"])
    # The PIN leads back to the page, where the rule that sees the story decides.
    opened = owner.post("/privacy/unlock/", {"pin": PIN, "next": _address(conflict)}, follow=True)
    assert opened.redirect_chain == [(_address(conflict), 302)]
    again = _sent(opened.content.decode(), f"{GROUP}.single_choice")
    answer = owner.post(f"{QUEUE}{conflict.pk}/fields/", again, follow=True)
    assert vault.GroupHasMultiTagEntries.public_message in answer.content.decode()
    group.refresh_from_db()
    assert group.single_choice is False


def test_a_page_made_without_the_pin_is_saved_without_it() -> None:
    """The story it did not count when it was made stays unsaid."""
    group, conflict = _group_that_only_the_pin_refuses()
    client = make_owner_client()
    sent = _sent(_page(client, _address(conflict)), f"{GROUP}.single_choice")
    unlock(client)
    position = group.position
    saved = client.post(f"{QUEUE}{conflict.pk}/fields/", sent, follow=True).content.decode()
    assert "Đã lưu lựa chọn." in saved
    assert "Đóng NSFW" in saved  # the session itself stays open
    group.refresh_from_db()
    assert (group.single_choice, group.position) == (True, position)


def test_after_the_pin_ended_a_hidden_conflict_answers_like_an_unknown_one(owner: Client) -> None:
    _, conflict = _story()
    sent = _sent(_page(owner, _address(conflict)), RATING)
    _lock(owner)
    before = snapshot(), SyncChange.objects.count()
    for conflict_id in (conflict.pk, new_id()):
        answer = owner.post(f"{QUEUE}{conflict_id}/fields/", sent)
        assert_pin_page(answer, back_to=f"{QUEUE}{conflict_id}/change/")
        assert CLOSED in _page(owner, answer["Location"])
        made_public = {**sent, "pv_mode": "PUBLIC"}
        assert owner.post(f"{QUEUE}{conflict_id}/fields/", made_public).status_code == 404
    unlock(owner)
    for conflict_id in (conflict.pk, new_id()):  # nor does a page made without it see one
        assert owner.post(f"{QUEUE}{conflict_id}/fields/", made_public).status_code == 404
    assert (snapshot(), SyncChange.objects.count()) == before


def test_the_two_buttons_do_not_send_the_mode_of_the_page(owner: Client) -> None:
    _, conflict = _story()
    choices = _page(owner, _address(conflict)).split('id="conflict-choices"', 1)[1]
    forms = re.findall(r"<form .*?</form>", choices, re.DOTALL)
    assert ['name="pv_mode" value="PRIVATE"' in one for one in forms] == [True, False, False]


# --- no value outside the page --------------------------------------------------------------------


def test_no_value_is_in_the_address_the_message_or_a_log(
    owner: Client, caplog: pytest.LogCaptureFixture
) -> None:
    conflict = _refused_wallet()
    with caplog.at_level(logging.DEBUG):
        refused = owner.post(f"{QUEUE}{conflict.pk}/fields/", form(conflict, WALLET))
        page = _page(owner, refused["Location"])
        saved = owner.post(
            f"{QUEUE}{conflict.pk}/fields/", form(conflict, RATING), follow=True
        ).content.decode()
    for address in [refused["Location"], *re.findall(r'(?:href|action|src)="([^"]*)"', page)]:
        assert CANARY not in address
    for sent in re.findall(r"<input[^>]*>", page):
        assert CANARY not in sent
    assert CANARY not in saved
    assert CANARY not in caplog.text


def test_a_stored_place_is_not_told_without_the_pin() -> None:
    here, there, place = 56_789_012, 43_210_987, "collection.collectionitem.position"
    item = leftover_item(make_collection(), make_fiction("Truyện thường"), position=here)
    record = record_of("collection.collectionitem", item.pk)
    record["row"] |= {"position": there, "note": "Kia"}
    conflict = hold("collection.collectionitem", item.pk, record)
    [with_pin] = [row for row in detail_of(conflict).rows if row.choice == place]
    assert (with_pin.here, with_pin.there) == (str(here), str(there))

    client = make_owner_client()
    page = _page(client, _address(conflict))
    again = _page(client, f"{_address(conflict)}?picked=1&there={place}")
    both = {"here": "(khác nhau)", "there": "(khác nhau)"}
    assert (_buttons(page)[place], _buttons(again)[place]) == (("here", both), ("there", both))
    answer = client.post(f"{QUEUE}{conflict.pk}/fields/", form(conflict, place, mode=PUBLIC))
    done = _page(client, answer["Location"])
    assert "Đã lưu lựa chọn." in done
    for text in (page, again, answer["Location"], done):
        assert str(here) not in text
        assert str(there) not in text
    item.refresh_from_db()
    assert (item.position, item.note) == (there, "")


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("decided_on", f"ngày lạ {CANARY}"),
        ("decided_on", 20_261_213),
        ("id", f"mã lạ {CANARY}"),
    ],
)
def test_a_version_with_a_value_this_app_cannot_read_opens_and_ours_can_be_kept(
    owner: Client, column: str, value: object, caplog: pytest.LogCaptureFixture
) -> None:
    account = make_account(f"Kênh {CANARY}", nsfw=True)
    for status in (FollowStatus.FOLLOWED, FollowStatus.UNFOLLOWED):
        add_decision(account.pk, mode=PRIVATE, now=NOW, status=status, decided_on=T0.date())
    record = record_of(ENTRY_ENTITY, account.pk)
    record["children"]["people.followdecision"][0][column] = value
    record["module"]["row"]["note"] = f"Kia {CANARY}"
    conflict = hold(ENTRY_ENTITY, account.pk, record)
    before = snapshot()
    with caplog.at_level(logging.DEBUG):
        page = _page(owner, _address(conflict))
        if column != "id":  # an id is no column of the page
            assert f"Ngày: {value}" in page
        kept = owner.post(f"{QUEUE}{conflict.pk}/keep/", form(conflict), follow=True)
    assert "Đã giữ bản máy này." in kept.content.decode()
    conflict.refresh_from_db()
    assert conflict.closed_how == ConflictClosed.KEPT_HERE
    assert len(snapshot()) == len(before)
    assert CANARY not in caplog.text
    assert str(value) not in caplog.text


@pytest.fixture
def reports() -> Iterator[list[str]]:
    """Django's error report of each request that failed."""
    found: list[str] = []

    def write(request: HttpRequest, **kwargs: Any) -> None:
        found.append(ExceptionReporter(request, *sys.exc_info()).get_traceback_html())

    got_request_exception.connect(write)
    yield found
    got_request_exception.disconnect(write)


def test_the_report_of_a_choice_that_fails_hides_both_versions(
    owner: Client, reports: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The write itself fails, when the mixed version is ready."""
    _, conflict = _story()
    sent = form(conflict, REVIEW)

    def fail(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if sql.startswith('UPDATE "fiction_fiction"'):
            raise DatabaseError("no write")
        return execute(sql, params, many, context)

    owner.raise_request_exception = False
    with caplog.at_level(logging.DEBUG), connection.execute_wrapper(fail):
        assert owner.post(f"{QUEUE}{conflict.pk}/fields/", sent).status_code == 500
    [report] = reports
    assert "resolve_by_field" in report
    assert CANARY not in report
    assert CANARY not in caplog.text
    conflict.refresh_from_db()
    assert conflict.closed_at is None
