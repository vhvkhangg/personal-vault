"""What is gone or changed since a backup, and one record then and now (docs/modules/sync.md →
Looking into a backup (S9a)). The backup is this database as it was a moment ago, in the form the
child process answers in; opening a real one: `test_open_backup_process`."""
# ruff: noqa: RUF001 - the en dash between two names is the one of the spec

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.views.debug import ExceptionReporter

from apps.collection.models import CollectionItem
from apps.collection.services import add_item, remove_item, reorder_items
from apps.collection.tests.factories import make_collection
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.services import update_film
from apps.film.tests.factories import make_film
from apps.finance import services as finance
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import book, currency_id, make_category, make_wallet, transfer
from apps.media.models import Media
from apps.media.services import add_media, delete_media
from apps.media.tests.factories import configure_drive, picture_bytes, upload
from apps.people import services as people
from apps.people.models import Credit, CreditRole, FollowStatus, RelationshipKind
from apps.people.tests.factories import link, make_account, make_person
from apps.sync import records, services
from apps.sync.models import Tombstone
from apps.sync.old_versions import Differences, OldVersion, State, differences, old_version
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, forget, item, record_now, with_rev
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, NameLanguage, SyncChange
from apps.vault.selectors import ReferenceList
from shared.ids import new_id
from shared.plain_json import encode
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db
PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
LATER = T0 + timedelta(days=1)
DAY = date(2026, 12, 13)
CREDIT, LEDGER = "people.credit", "finance.ledgerentry"
NOT_READ = "Chưa đọc được bản sao lưu này. Thử lại, hoặc chọn một bản khác."
GONE, TRASHED, CHANGED = State.GONE, State.TRASHED, State.CHANGED


def _backup() -> services.OpenBackup:
    """This database now, as an opened backup holds it."""
    rows = {(entity, pk): record for entity, pk, record in records.every_record()}
    return services.OpenBackup(
        name="desktop-20261220-081532.bak.age",
        local_time=datetime(2026, 12, 20, 8, 15, 32),
        records={
            key: json.loads(json.dumps(record, default=encode)) for key, record in rows.items()
        },
    )


def _since(then: services.OpenBackup, search: str = "") -> Differences:
    return differences(then, mode=PRIVATE, search=search)


def _lines(then: services.OpenBackup, search: str = "") -> list[tuple[State, str, str]]:
    return [(line.state, line.kind, line.name) for line in _since(then, search).lines]


def _one(then: services.OpenBackup, entity: str, entity_id: UUID) -> OldVersion:
    found = old_version(then, entity, entity_id, mode=PRIVATE)
    assert found is not None
    return found


def _then_and_now(version: OldVersion) -> dict[str, tuple[str, str]]:
    return {row.field: (row.there, row.here) for row in version.rows}


def _differing(version: OldVersion) -> set[str]:
    return {row.field for row in version.rows if row.differs}


def _purge(entry: Entry) -> None:
    vault.trash_entry(entry.pk, mode=PRIVATE, now=LATER)
    vault.purge_entry(entry.pk, mode=PRIVATE)


def _review(entry: Entry, text: str) -> None:
    update_fiction(entry.pk, mode=PRIVATE, now=LATER, changes={"review": text})


# --- the state of a record ---------------------------------------------------------------------


def test_nothing_differs_right_after_a_backup() -> None:
    story = make_fiction("Mèo")
    then = _backup()
    assert _since(then) == Differences(lines=[], gone=0, trashed=0, changed=0)
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert (version.state, version.kind, version.name) == (State.EQUAL, "Truyện", "Mèo")
    assert _differing(version) == set()
    assert version.is_open_here


def test_a_gone_story_is_a_line_and_shows_all_it_held() -> None:
    story = make_fiction("Mèo")
    _review(story, "Nhận xét cũ")
    then = _backup()
    _purge(story)
    found = _since(then)
    assert (found.gone, found.trashed, found.changed) == (1, 0, 0)
    [line] = found.lines
    assert (line.entity, line.entity_id) == (ENTRY_ENTITY, story.pk)
    assert (line.state, line.kind, line.name) == (GONE, "Truyện", "Mèo")
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert (version.state, version.name, version.is_open_here) == (GONE, "Mèo", False)
    assert _then_and_now(version)["Nhận xét"] == ("Nhận xét cũ", "—")


def test_a_changed_story_shows_the_field_that_changed() -> None:
    story = make_fiction("Mèo")
    _review(story, "Dòng một\nDòng hai")
    then = _backup()
    _review(story, "Mới")
    assert _lines(then) == [(CHANGED, "Truyện", "Mèo")]
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert version.state is CHANGED
    assert _then_and_now(version)["Nhận xét"] == ("Dòng một\nDòng hai", "Mới")
    assert _differing(version) == {"Nhận xét"}  # not "Sửa lần cuối", though it is another moment
    assert version.is_open_here


def test_a_story_in_the_trash_now_and_not_then() -> None:
    story = make_fiction("Mèo")
    then = _backup()
    _review(story, "Mới")
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    assert _lines(then) == [(TRASHED, "Truyện", "Mèo")]
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert (version.state, version.is_open_here) == (TRASHED, False)
    assert _differing(version) == {"Nhận xét", "Vào thùng rác lúc"}


def test_a_story_taken_out_of_the_trash_since_has_changed() -> None:
    story = make_fiction("Mèo")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    then = _backup()
    vault.restore_entry(story.pk, mode=PRIVATE, now=LATER)
    assert _lines(then) == [(CHANGED, "Truyện", "Mèo")]


def test_a_story_added_since_is_not_listed() -> None:
    then = _backup()
    story = make_fiction("Mèo")
    assert _lines(then) == []
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert (version.state, version.kind, version.name) == (State.NEW, "Truyện", "Mèo")
    assert version.is_open_here
    assert _then_and_now(version)["Tên của mục"][0] == "—"


def _edited_back() -> services.OpenBackup:
    story = make_fiction()
    _review(story, "Cũ")
    then = _backup()
    _review(story, "Mới")
    _review(story, "Cũ")
    return then


def _tag_taken_off_and_put_on_again() -> services.OpenBackup:
    story = make_fiction()
    group = vault.create_group(mode=PRIVATE, name="Nhóm")
    tags = [vault.create_tag(group.pk, mode=PRIVATE, name=name) for name in ("Vui", "Buồn")]
    for tag in tags:
        vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    then = _backup()
    vault.untag_entry(story.pk, tags[0].pk, mode=PRIVATE, now=LATER)
    vault.tag_entry(story.pk, tags[0].pk, mode=PRIVATE, now=LATER)
    return then


def _trashed_twice() -> services.OpenBackup:
    story = make_fiction()
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    then = _backup()
    vault.restore_entry(story.pk, mode=PRIVATE, now=LATER)
    vault.trash_entry(story.pk, mode=PRIVATE, now=LATER)
    return then


def _collection_item_moved() -> services.OpenBackup:
    shelf = make_collection()
    first, second = make_fiction("Một"), make_fiction("Hai")
    for story in (first, second):
        add_item(shelf.pk, mode=PUBLIC, entry_id=story.pk, position=1)
    return _backup_then(lambda: _move_items(shelf.pk))


def _move_items(shelf: UUID) -> None:
    ids = list(CollectionItem.objects.filter(collection_id=shelf).values_list("pk", flat=True))
    reorder_items(shelf, mode=PRIVATE, item_ids=list(reversed(ids)))


def _credit_moved() -> services.OpenBackup:
    story = make_fiction()
    credits = [
        people.add_credit(
            story.pk, mode=PRIVATE, person_id=make_person(name).pk, role=CreditRole.AUTHOR
        )
        for name in ("A", "B")
    ]
    return _backup_then(
        lambda: people.update_credit(credits[1].pk, mode=PRIVATE, changes={"position": 1})
    )


def _backup_then(change: Callable[[], object]) -> services.OpenBackup:
    then = _backup()
    change()
    return then


@pytest.mark.parametrize(
    "scene",
    [
        _edited_back,
        _tag_taken_off_and_put_on_again,
        _trashed_twice,
        _collection_item_moved,
        _credit_moved,
    ],
)
def test_the_content_counts_and_not_the_writes(scene: Callable[[], services.OpenBackup]) -> None:
    then = scene()
    now = _backup().records
    touched = [key for key, record in then.records.items() if record != now[key]]
    assert touched, "something was written since"
    assert _lines(then) == []
    for entity, entity_id in touched:
        version = _one(then, entity, entity_id)
        assert version.state is State.EQUAL
        assert _differing(version) == set()  # the page colours nothing either


def test_two_follow_decisions_of_one_day_in_the_other_order() -> None:
    account = make_account("Kênh")
    first, _ = (
        people.add_decision(account.pk, mode=PRIVATE, now=T0, status=status, decided_on=T0.date())
        for status in (FollowStatus.FOLLOWED, FollowStatus.UNFOLLOWED)
    )
    then = _backup()
    people.remove_decision(first.pk, mode=PRIVATE, now=LATER)
    people.add_decision(
        account.pk, mode=PRIVATE, now=LATER, status=FollowStatus.FOLLOWED, decided_on=T0.date()
    )
    assert _lines(then) == [(CHANGED, "Tài khoản", "Kênh")]  # the current decision is another one
    version = _one(then, ENTRY_ENTITY, account.pk)
    assert _differing(version) == {"Quyết định follow"}
    before, after = _then_and_now(version)["Quyết định follow"]
    assert before.index("Đã unfollow") < before.index("Đã follow")  # the current one first
    assert after.index("Đã follow") < after.index("Đã unfollow")


def test_a_follow_decision_entered_again_on_a_day_of_its_own_changes_nothing() -> None:
    account = make_account("Kênh")
    first, _ = (
        people.add_decision(account.pk, mode=PRIVATE, now=LATER, status=status, decided_on=day)
        for status, day in (
            (FollowStatus.FOLLOWED, T0.date()),
            (FollowStatus.UNFOLLOWED, LATER.date()),
        )
    )
    then = _backup()
    people.remove_decision(first.pk, mode=PRIVATE, now=LATER)
    people.add_decision(
        account.pk, mode=PRIVATE, now=LATER, status=FollowStatus.FOLLOWED, decided_on=T0.date()
    )
    assert _lines(then) == []
    version = _one(then, ENTRY_ENTITY, account.pk)
    assert version.state is State.EQUAL
    assert _differing(version) == set()
    before, after = _then_and_now(version)["Quyết định follow"]
    assert before == after
    assert before.index("Đã unfollow") < before.index("Đã follow")


def test_tag_groups_in_another_order_have_changed() -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm")
    then = _backup()
    vault.update_group(group.pk, mode=PRIVATE, name="Nhóm", single_choice=False, position=9)
    assert _lines(then) == [(CHANGED, "Nhóm tag", "Nhóm")]
    assert _differing(_one(then, "vault.taggroup", group.pk)) == {"Thứ tự"}


# --- what is gone with another -------------------------------------------------------------------


@pytest.fixture
def pictures(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure_drive(settings, tmp_path / "drive", monkeypatch)


def _picture(entry: Entry, *, color: str = "red") -> Media:
    [row] = add_media(
        entry.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color=color))], now=T0
    )
    return row


@pytest.mark.usefixtures("pictures")
def test_what_went_with_a_story_is_counted_on_its_page_and_not_listed() -> None:
    story, shelf = make_fiction("Mèo"), make_collection()
    for color in ("red", "blue", "green"):
        _picture(story, color=color)
    for name in ("A", "B"):
        people.add_credit(
            story.pk, mode=PRIVATE, person_id=make_person(name).pk, role=CreditRole.AUTHOR
        )
    add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    then = _backup()
    _purge(story)
    assert _lines(then) == [(GONE, "Truyện", "Mèo")]
    assert _since(then).gone == 1
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert list(version.gone_beside.items()) == [
        ("Ảnh", 3), ("Mục trong bộ sưu tập", 1), ("Người tham gia", 2),
    ]  # fmt: skip


@pytest.mark.usefixtures("pictures")
def test_what_was_deleted_before_the_story_is_a_line_of_its_own() -> None:
    story, writer = make_fiction("Mèo"), make_person("Nguyễn Văn Thử")
    credit = people.add_credit(story.pk, mode=PRIVATE, person_id=writer.pk, role=CreditRole.AUTHOR)
    picture = _picture(story)
    then = _backup()
    people.remove_credit(credit.pk, mode=PRIVATE)
    _purge(story)
    assert _lines(then) == [
        (GONE, "Truyện", "Mèo"),
        (GONE, "Người tham gia", "Mèo – Nguyễn Văn Thử"),
    ]
    assert _one(then, ENTRY_ENTITY, story.pk).gone_beside == {"Ảnh": 1}
    assert not Media.objects.filter(pk=picture.pk).exists()


def test_a_ledger_entry_deleted_before_its_wallet_is_a_line_of_its_own() -> None:
    wallet = make_wallet("Ví thử")
    entry = book(wallet, make_category(), "45000", occurred_on=DAY)
    then = _backup()
    finance.delete_ledger_entry(entry.pk, mode=PRIVATE)
    _purge(wallet)
    assert _lines(then) == [
        (GONE, "Ví", "Ví thử mẫu"),
        (GONE, "Giao dịch", "Ví thử mẫu – 13/12/2026"),
    ]
    assert _one(then, ENTRY_ENTITY, wallet.pk).gone_beside == {}


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


def _story_with_a_credit() -> tuple[Entry, Credit]:
    story = make_fiction("Mèo")
    person = make_person("A")
    return story, people.add_credit(
        story.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.AUTHOR
    )


def _receive_delete(drive: Path, entity: str, entity_id: UUID, *, base: UUID) -> None:
    gone = item(entity, entity_id, base=base, rev=new_id(), record=None, operation="tombstone")
    deliver(drive, [gone])
    services.apply_received(now=NOW)


def test_a_credit_the_other_machine_deleted_before_the_story_is_a_line_too(desktop: Path) -> None:
    story, credit = _story_with_a_credit()
    then = _backup()
    _receive_delete(desktop, CREDIT, credit.pk, base=credit.rev)
    assert not Credit.objects.exists()
    _purge(story)
    assert _lines(then) == [(GONE, "Truyện", "Mèo"), (GONE, "Người tham gia", "Mèo – A")]
    assert _one(then, ENTRY_ENTITY, story.pk).gone_beside == {}


def test_what_went_with_a_story_the_other_machine_deleted_is_counted(desktop: Path) -> None:
    story, _ = _story_with_a_credit()
    # The other machine knew the credit: its delete says so, or a conflict would hold it back.
    took = [{"entity": CREDIT, "id": str(row.pk), "revs": [str(row.rev)]}
            for row in Credit.objects.all()]  # fmt: skip
    then = _backup()
    gone = item(ENTRY_ENTITY, story.pk, base=Entry.objects.get(pk=story.pk).rev, rev=new_id(),
                record=None, operation="tombstone", took=took)  # fmt: skip
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    assert Tombstone.objects.filter(entity_id=story.pk).exists()
    assert _lines(then) == [(GONE, "Truyện", "Mèo")]
    assert _one(then, ENTRY_ENTITY, story.pk).gone_beside == {"Người tham gia": 1}


def test_a_credit_deleted_and_received_again_before_the_backup_went_with_its_story(
    desktop: Path,
) -> None:
    story, credit = _story_with_a_credit()
    record = record_now(CREDIT, credit.pk)
    assert record is not None
    people.remove_credit(credit.pk, mode=PRIVATE)
    deleted = SyncChange.objects.get(entity_id=credit.pk, operation="tombstone")
    rev = new_id()
    deliver(desktop, [item(CREDIT, credit.pk, base=deleted.rev, rev=rev,
                           record=with_rev(record, rev))])  # fmt: skip
    services.apply_received(now=NOW)
    assert Credit.objects.filter(pk=credit.pk).exists()
    then = _backup()
    _purge(story)
    assert _lines(then) == [(GONE, "Truyện", "Mèo")]
    assert _one(then, ENTRY_ENTITY, story.pk).gone_beside == {"Người tham gia": 1}


def test_a_relationship_of_two_gone_people_is_counted_once() -> None:
    first, second = make_person("A"), make_person("B")
    link(first, second)
    then = _backup()
    _purge(first)
    _purge(second)
    assert _lines(then) == [(GONE, "Người", "A"), (GONE, "Người", "B")]
    assert _one(then, ENTRY_ENTITY, first.pk).gone_beside == {"Mối quan hệ": 1}
    assert _one(then, ENTRY_ENTITY, second.pk).gone_beside == {}


def test_what_went_with_a_record_the_backup_does_not_have_is_a_line() -> None:
    entry = book(make_wallet("Ví cũ"), make_category(), "45000", occurred_on=DAY)
    then = _backup()
    wallet = make_wallet("Ví mới")
    finance.update_ledger_entry(
        entry.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"wallet": wallet.pk}
    )
    vault.delete_record(wallet)  # as the other machine may, where the entry was not there yet
    assert _lines(then) == [(GONE, "Giao dịch", "Ví cũ mẫu – 13/12/2026")]


def test_a_record_that_is_gone_without_any_delete_known_is_a_line() -> None:
    story, _ = _story_with_a_credit()
    then = _backup()
    forget(story.pk)
    assert _lines(then) == [(GONE, "Truyện", "Mèo"), (GONE, "Người tham gia", "Mèo – A")]


def test_every_level_of_what_a_delete_took_counts_but_not_what_is_here_or_was_never_there() -> None:
    story, credit = _story_with_a_credit()
    here, below = make_fiction("Chó"), new_id()
    then = _backup()
    # No table of today hangs from a credit: a record the delete took one level further down.
    then.records["vault.tag", below] = {"model": "vault.tag", "row": {"name": "Sâu hơn"}}
    _purge(story)
    change = SyncChange.objects.get(entity_id=story.pk, operation="tombstone")
    assert change.took is not None
    change.took += [
        {"entity": entity, "id": str(pk), "rev": str(new_id())}
        for entity, pk in (
            ("vault.tag", below), (ENTRY_ENTITY, here.pk), ("vault.tag", new_id()),
        )
    ]  # fmt: skip
    change.save()
    assert _lines(then) == [(GONE, "Truyện", "Mèo")]
    beside = _one(then, ENTRY_ENTITY, story.pk).gone_beside
    assert beside == {"Người tham gia": 1, "Tag": 1}
    assert not Credit.objects.filter(pk=credit.pk).exists()


def test_only_the_newest_delete_says_what_went_with_a_record() -> None:
    story, credit = _story_with_a_credit()
    # Deleted once before, with the credit; both came back from the other machine since.
    SyncChange.objects.create(
        entity=ENTRY_ENTITY, entity_id=story.pk, rev=new_id(), operation="tombstone",
        took=[{"entity": CREDIT, "id": str(credit.pk), "rev": str(credit.rev)}],
    )  # fmt: skip
    then = _backup()
    people.remove_credit(credit.pk, mode=PRIVATE)
    _purge(story)
    assert _lines(then) == [(GONE, "Truyện", "Mèo"), (GONE, "Người tham gia", "Mèo – A")]
    assert _one(then, ENTRY_ENTITY, story.pk).gone_beside == {}


def test_a_deleted_link_between_two_that_are_here_is_a_line() -> None:
    row = link(make_person("A"), make_person("B"))
    shelf, story = make_collection("Kệ"), make_fiction("Mèo")
    item = add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    then = _backup()
    people.remove_relationship(row.pk, mode=PRIVATE)
    remove_item(item.pk, mode=PRIVATE)
    assert sorted(_lines(then)) == [
        (GONE, "Mối quan hệ", _name_of_pair(then, row.pk)),
        (GONE, "Mục trong bộ sưu tập", "Kệ – Mèo"),
    ]


def _name_of_pair(then: services.OpenBackup, pk: UUID) -> str:
    """The smaller id stands first, and the two people were made in one moment."""
    names = {str(p.pk): p.names.get().text for p in Entry.objects.all()}
    row = then.records["people.relationship", pk]["row"]
    return f"{names[row['person_a_id']]} – {names[row['person_b_id']]}"


def test_a_link_changed_to_another_kind_since() -> None:
    row = link(make_person("A"), make_person("B"), kind=RelationshipKind.FRIEND)
    then = _backup()
    people.update_relationship(row.pk, mode=PRIVATE, changes={"kind": RelationshipKind.FAMILY})
    version = _one(then, "people.relationship", row.pk)
    assert (version.state, version.kind) == (CHANGED, "Mối quan hệ")
    assert _then_and_now(version)["Kiểu quan hệ"] == ("Bạn bè", "Gia đình")


# --- names -------------------------------------------------------------------------------------


@pytest.mark.usefixtures("pictures")
def test_a_record_without_a_name_reads_as_its_entries_then_its_date() -> None:
    story = make_fiction("Mèo")
    # 20:00 on the 1st in UTC is already the 2nd in Vietnam.
    [picture] = add_media(
        story.pk, mode=PRIVATE, files=[upload()], now=datetime.fromisoformat("2026-06-01T20:00Z")
    )
    sent = transfer(make_wallet("Ví một"), make_wallet("Ví hai"), "1000", occurred_on=DAY)
    then = _backup()
    delete_media(picture.pk, mode=PRIVATE)
    finance.delete_ledger_entry(sent.pk, mode=PRIVATE)
    assert _lines(then) == [
        (GONE, "Ảnh", "Mèo – 02/06/2026"),
        (GONE, "Giao dịch", "Ví một mẫu – Ví hai mẫu – 13/12/2026"),
    ]


def test_a_record_with_neither_a_name_nor_a_link_reads_as_a_dash() -> None:
    then = _backup()
    then.records[CREDIT, new_id()] = {
        "model": CREDIT,
        "row": {"work_id": str(new_id()), "person_id": str(new_id()), "role": "author"},
    }
    assert _lines(then) == [(GONE, "Người tham gia", "—")]


def test_a_reference_row_reads_by_its_vietnamese_name() -> None:
    then = _backup()
    dollar = currency_id("USD")
    name = then.records["vault.currency", dollar]["row"]["name_vi"]
    common = then.records["vault.currency", dollar]["row"]["common"]
    vault.set_reference_common(ReferenceList.CURRENCY, dollar, mode=PRIVATE, common=not common)
    assert _lines(then) == [(CHANGED, "Tiền tệ", name)]


def test_a_renamed_story_is_found_by_both_names_and_listed_by_the_old_one() -> None:
    story = make_fiction("Mèo Đen")
    vault.add_name(story.pk, mode=PRIVATE, text="Black Cat", language=NameLanguage.EN,
                   primary=False, now=T0)  # fmt: skip
    _review(make_fiction("Chó"), "Cũ")
    then = _backup()
    vault.rename_entry(story.pk, mode=PRIVATE, now=LATER, text="Hổ Trắng")
    _purge(make_fiction("Mèo mới"))  # never in the backup
    line = (CHANGED, "Truyện", "Mèo Đen")
    assert _lines(then) == [line]
    for search in ("mèo đen", "HỔ", "black", "  cat  "):
        assert _lines(then, search) == [line], search
    assert _lines(then, "chó") == []  # there, but the same as now
    assert _one(then, ENTRY_ENTITY, story.pk).name == "Mèo Đen"


def test_a_search_finds_a_link_by_the_name_shown_and_leaves_the_totals() -> None:
    story = make_fiction("Mèo")
    credit = people.add_credit(
        story.pk, mode=PRIVATE, person_id=make_person("Nguyễn Văn Thử").pk, role=CreditRole.AUTHOR
    )
    other = make_fiction("Chó")
    then = _backup()
    people.remove_credit(credit.pk, mode=PRIVATE)
    _review(other, "Mới")
    found = _since(then, "văn thử")
    assert [line.name for line in found.lines] == ["Mèo – Nguyễn Văn Thử"]
    assert (found.gone, found.changed) == (1, 1)


def test_a_link_to_a_record_gone_since_says_so() -> None:
    story, movie = make_fiction("Truyện gốc"), make_film("Phim")
    update_film(movie.pk, mode=PRIVATE, now=T0, changes={"adapted_from": story.pk})
    then = _backup()
    _purge(story)
    version = _one(then, ENTRY_ENTITY, movie.pk)
    assert version.state is CHANGED
    assert _then_and_now(version)["Chuyển thể từ"] == ("Truyện gốc (đã mất)", "—")


def test_a_link_to_a_record_renamed_since_reads_as_now_and_is_equal() -> None:
    story, movie = make_fiction("Truyện gốc"), make_film("Phim")
    update_film(movie.pk, mode=PRIVATE, now=T0, changes={"adapted_from": story.pk})
    then = _backup()
    vault.rename_entry(story.pk, mode=PRIVATE, now=LATER, text="Tên mới")
    version = _one(then, ENTRY_ENTITY, movie.pk)
    assert version.state is State.EQUAL
    assert _then_and_now(version)["Chuyển thể từ"] == ("Tên mới", "Tên mới")


def test_a_tag_deleted_since() -> None:
    story = make_fiction("Mèo")
    group = vault.create_group(mode=PRIVATE, name="Cảm xúc")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Buồn")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    then = _backup()
    vault.delete_tag(tag.pk, mode=PRIVATE)
    assert _lines(then) == [(GONE, "Tag", "Buồn"), (CHANGED, "Truyện", "Mèo")]
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert _then_and_now(version)["Tag của mục"] == ("Tag: Buồn (đã mất)", "—")
    assert _then_and_now(_one(then, "vault.tag", tag.pk))["Nhóm"] == ("Cảm xúc", "—")


# --- amounts -----------------------------------------------------------------------------------


def test_an_amount_reads_as_money_also_when_its_wallet_is_gone() -> None:
    wallet = make_wallet(currency_id=currency_id("USD"), opening_balance="1500.00")
    entry = book(wallet, make_category(), "12.34", occurred_on=DAY)
    then = _backup()
    finance.update_ledger_entry(
        entry.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"amount": "20.00"}
    )
    version = _one(then, LEDGER, entry.pk)
    assert _then_and_now(version)["Số tiền"] == ("12.34 USD", "20.00 USD")
    finance.delete_ledger_entry(entry.pk, mode=PRIVATE)
    _purge(wallet)
    rows = _then_and_now(_one(then, LEDGER, entry.pk))
    assert rows["Số tiền"] == ("12.34 USD", "—")
    assert rows["Ví"] == ("Ví thử mẫu (đã mất)", "—")
    gone = _then_and_now(_one(then, ENTRY_ENTITY, wallet.pk))
    assert gone["Số dư đầu"] == ("1500.00 USD", "—")


# --- the list ----------------------------------------------------------------------------------


def test_the_order_of_the_lines_is_state_then_entries_first_then_name() -> None:
    gone = [make_fiction(name) for name in ("Zebra", "Đào", "Dừa")]
    trashed, edited = make_fiction("Bưởi"), make_fiction("Cam")
    a_group = vault.create_group(mode=PRIVATE, name="An")
    then = _backup()
    vault.delete_group(a_group.pk, mode=PRIVATE)
    for story in gone:
        _purge(story)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=LATER)
    _review(edited, "Mới")
    assert _lines(then) == [
        (GONE, "Truyện", "Dừa"),
        (GONE, "Truyện", "Đào"),
        (GONE, "Truyện", "Zebra"),
        (GONE, "Nhóm tag", "An"),
        (TRASHED, "Truyện", "Bưởi"),
        (CHANGED, "Truyện", "Cam"),
    ]
    found = _since(then)
    assert (found.gone, found.trashed, found.changed) == (4, 1, 1)


def test_the_number_of_queries_does_not_grow_with_the_entries() -> None:
    def queries(count: int) -> int:
        stories = [make_fiction(f"Truyện {count} {number}") for number in range(count)]
        writer = make_person(f"Người {count}")
        for story in stories:
            people.add_credit(story.pk, mode=PRIVATE, person_id=writer.pk, role=CreditRole.AUTHOR)
        then = _backup()
        for story in stories[::2]:
            _purge(story)
        for story in stories[1::2]:
            _review(story, "Mới")
        with CaptureQueriesContext(connection) as captured:
            assert len(_lines(then)) == count
        return len(captured)

    assert queries(2) == queries(12)


@pytest.mark.parametrize("purged", [True, False])
def test_all_that_is_read_is_one_state(purged: bool) -> None:
    """One transaction from the first read to the last: nothing deleted in between looks lost."""
    wallet = make_wallet("Ví thử")
    entry = book(wallet, make_category(), "45000", occurred_on=DAY)
    story, _ = _story_with_a_credit()
    then = _backup()
    if purged:
        _purge(story)
    for look in (
        lambda: _since(then),
        lambda: _one(then, LEDGER, entry.pk),
        lambda: _one(then, ENTRY_ENTITY, story.pk),
    ):
        with CaptureQueriesContext(connection) as captured:
            look()
        statements = [query["sql"].split()[0] for query in captured]
        assert statements[0] == "SAVEPOINT"  # the test's own transaction is around it
        assert statements[-1] == "RELEASE"
        assert set(statements[1:-1]) == {"SELECT"}


# --- privacy -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "now", "lost"),
    [(True, True, False), (True, False, True), (False, True, False), (False, False, False)],
)
def test_whether_the_story_had_the_mark_then_and_not_now(
    before: bool, now: bool, lost: bool
) -> None:
    story = make_fiction("CANARY-PRIVATE", nsfw=before)
    then = _backup()
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=now, now=LATER)
    assert _one(then, ENTRY_ENTITY, story.pk).lost_nsfw_mark is lost


@pytest.mark.parametrize("nsfw", [True, False])
def test_a_gone_story_says_whether_it_had_the_mark(nsfw: bool) -> None:
    story = make_fiction("CANARY-PRIVATE", nsfw=nsfw)
    then = _backup()
    _purge(story)
    assert _one(then, ENTRY_ENTITY, story.pk).lost_nsfw_mark is nsfw


def test_without_the_pin_nothing_is_read() -> None:
    story = make_fiction("CANARY-PRIVATE", nsfw=True)
    then = _backup()
    with CaptureQueriesContext(connection) as captured:
        with pytest.raises(services.NeedsPin):
            differences(then, mode=PUBLIC)
        for entity in (ENTRY_ENTITY, "vault.unknown"):
            with pytest.raises(services.NeedsPin):
                old_version(then, entity, story.pk, mode=PUBLIC)
    assert len(captured) == 0


def test_a_name_is_in_no_repr() -> None:
    story = make_fiction("CANARY-PRIVATE", nsfw=True)
    then = _backup()
    _purge(story)
    assert "CANARY" not in repr(_since(then))
    assert "CANARY" not in repr(_since(then).lines)
    version = _one(then, ENTRY_ENTITY, story.pk)
    assert any("CANARY-PRIVATE" in row.there for row in version.rows)
    assert "CANARY" not in repr(version) + repr(version.rows)


def _compare_all(then: services.OpenBackup, entity_id: UUID) -> object:
    return differences(then, mode=PRIVATE, search="CANARY-PRIVATE")


def _compare_one(then: services.OpenBackup, entity_id: UUID) -> object:
    return old_version(then, ENTRY_ENTITY, entity_id, mode=PRIVATE)


@pytest.mark.parametrize(
    ("compare", "table"),
    [
        (_compare_all, "vault_taggroup"),  # after every entry
        (_compare_one, "vault_entryname"),  # after the story's own row
        (_compare_all, "vault_syncchange"),
        (_compare_one, "vault_syncchange"),
    ],
)
def test_a_read_that_fails_half_way_shows_and_logs_no_value(
    compare: Callable[[services.OpenBackup, UUID], object],
    table: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    story = make_fiction("CANARY-PRIVATE", nsfw=True)
    link(make_person("CANARY-PRIVATE A", nsfw=True), make_person("CANARY-PRIVATE B", nsfw=True))
    then = _backup()
    if table == "vault_syncchange":
        _purge(story)

    def fail(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if f'FROM "{table}"' in sql:
            raise DatabaseError("damaged near CANARY-PRIVATE")
        return execute(sql, params, many, context)

    with (
        caplog.at_level(logging.DEBUG),
        connection.execute_wrapper(fail),
        pytest.raises(services.BackupUnread) as caught,
    ):
        compare(then, story.pk)
    refused = caught.value
    assert str(refused) == NOT_READ
    assert "DatabaseError" in caplog.text
    assert "CANARY" not in caplog.text
    assert caught.tb.tb_next is not None  # this test's own frames hold the story: left out
    assert caught.tb.tb_next.tb_next is not None
    report = ExceptionReporter(None, caught.type, refused, caught.tb.tb_next.tb_next)
    page = report.get_traceback_html()
    assert "sensitive_variables_wrapper" in page  # the frame that holds the search
    assert "fixed_texts" in page
    assert "CANARY" not in page


@pytest.mark.parametrize("entity", ["vault.unknown", "fiction.fiction", "users.user", "nothing"])
def test_what_is_no_kind_of_record_is_not_found_and_nothing_is_read(entity: str) -> None:
    story = make_fiction()
    then = _backup()
    with CaptureQueriesContext(connection) as captured:
        assert old_version(then, entity, story.pk, mode=PRIVATE) is None
    assert len(captured) == 0


def test_an_id_in_neither_is_not_found() -> None:
    assert old_version(_backup(), ENTRY_ENTITY, new_id(), mode=PRIVATE) is None


def test_looking_changes_nothing() -> None:
    story = make_fiction()
    then = _backup()
    _purge(story)
    changes, now = SyncChange.objects.count(), _backup()
    _since(then)
    _one(then, ENTRY_ENTITY, story.pk)
    assert SyncChange.objects.count() == changes
    assert _backup() == now
