"""Choosing per field in a conflict (docs/modules/sync.md → Choosing per field): the version mixed
from both machines, what the modules' own rules refuse, and what an NSFW mark does. The page:
`test_pick_fields_page`."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pytest_django.fixtures import Settings

from apps.assistant.models import Chunk
from apps.collection import services as collection
from apps.collection.models import Collection, CollectionItem
from apps.collection.tests.factories import leftover_item, make_collection
from apps.feed import services as feed
from apps.feed.tests.factories import source as make_source
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.services import update_film
from apps.film.tests.factories import make_film
from apps.finance import services as finance
from apps.finance.models import Category, CategoryFlow, LedgerEntry, Wallet
from apps.finance.tests.factories import MARK as FINANCE_NOTE
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import book, currency_id, make_category, make_wallet, transfer
from apps.location import selectors as location_reads
from apps.location import services as location
from apps.location.tests.factories import make_place
from apps.media import selectors as media_selectors
from apps.media.services import add_media
from apps.media.tests.factories import private_picture, upload
from apps.people import selectors as people_reads
from apps.people import services as people
from apps.people.models import Credit, FollowDecision, FollowStatus, PersonRole, RelationshipKind
from apps.people.tests.factories import make_account, make_person
from apps.sync import services
from apps.sync.models import AppliedChange, Conflict, ConflictClosed
from apps.sync.services import Side
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.held import (
    CHOSEN_AT,
    MARK,
    PRIVATE,
    PUBLIC,
    detail_of,
    hold,
    picks,
    record_of,
    seen,
    settle,
)
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines, record_now, snapshot
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import (
    ENTRY_ENTITY,
    Entry,
    SyncChange,
    SyncOperation,
    Tag,
    TagGroup,
)
from shared.money import AMOUNT_LIMIT
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db
REVIEW = "fiction.fiction.review"
RATING = "vault.entry.rating"
TAGS, NAMES = "vault.entrytag", "vault.entryname"
LEDGER, CATEGORY = "finance.ledgerentry", "finance.category"
TAG, GROUP = "vault.tag", "vault.taggroup"
DAY = date(2026, 12, 13)


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


@pytest.fixture
def machines(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> TwoMachines:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    return TwoMachines(settings.DATA_DIR)


def _tag(name: str, group: TagGroup | None = None) -> UUID:
    group = group or vault.create_group(mode=PRIVATE, name=f"Nhóm của {name}")
    return vault.create_tag(group.pk, mode=PRIVATE, name=name).pk


def _put(entry: Entry, tag_id: UUID) -> None:
    vault.tag_entry(entry.pk, tag_id, mode=PRIVATE, now=T0)


def _tags(entry: Entry) -> set[UUID]:
    return {tag.pk for tag in vault_reads.list_entry_tags(entry.pk, mode=PRIVATE)}


def _found(text: str) -> list[UUID]:
    groups = vault_reads.search_global(text, mode=PUBLIC, tag_ids=()).groups
    return [entry.pk for group in groups for entry in group.items]


def _refused(conflict: Conflict, *there: str, says: str, mode: PrivacyMode = PRIVATE) -> None:
    """The choice is refused with that text, and nothing at all is written."""

    def everything() -> tuple[Any, ...]:
        return (
            snapshot(), list(SyncChange.objects.values()), list(Conflict.objects.values()),
            AppliedChange.objects.count(), Chunk.objects.count(),
        )  # fmt: skip

    before = everything()
    with pytest.raises(services.FieldsRefused) as refused:
        settle(conflict, *there, mode=mode)
    assert refused.value.public_message == f"Chưa lưu được: {says}"
    assert everything() == before


# --- the version mixed from both -----------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_the_owners_example_ends_the_same_on_both_machines(machines: TwoMachines) -> None:
    """Points and a review on the laptop, a tag on the desktop: the story has all three."""
    story, tag = make_fiction("Mèo"), _tag("Hay")
    machines.sync_both()  # the laptop has them too, and edits
    vault.set_rating(story.pk, mode=PRIVATE, rating=8, now=T0)
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Cuốn hút"})
    machines.on("desktop")
    _put(story, tag)
    machines.on("laptop")
    machines.sync_both()  # its edit arrives on the desktop
    conflict = Conflict.objects.get(closed_at__isnull=True)
    theirs = conflict.incoming_item()["rev"]

    assert settle(conflict, RATING, REVIEW) == []

    row = Entry.objects.get(pk=story.pk)
    assert (row.rating, row.updated_at, _tags(story)) == (8, CHOSEN_AT, {tag})
    assert record_of(ENTRY_ENTITY, story.pk)["module"]["row"]["review"] == "Cuốn hút"
    [change] = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    assert (str(change.base_rev), change.rev) == (theirs, row.rev)
    assert change.operation == SyncOperation.UPSERT
    conflict.refresh_from_db()
    assert (conflict.closed_at, conflict.closed_how) == (
        CHOSEN_AT, ConflictClosed.CHOSEN_BY_FIELD,
    )  # fmt: skip
    assert conflict.get_closed_how_display() == "chọn từng trường"
    assert _found("Cuốn hút") == [story.pk]
    result = record_now(ENTRY_ENTITY, story.pk)

    machines.sync_both()  # the laptop applies it, whatever it still held on the story
    assert record_now(ENTRY_ENTITY, story.pk) == result
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
def test_the_laptops_own_conflict_on_the_record_closes(machines: TwoMachines) -> None:
    story = make_fiction("Mèo")
    machines.sync_both()
    vault.set_rating(story.pk, mode=PRIVATE, rating=8, now=T0)
    machines.on("desktop")
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"review": "Ở đây"})
    services.push(now=NOW)
    machines.on("laptop")
    machines.sync_both()  # each machine now has the other's edit as a conflict
    settle(Conflict.objects.get(closed_at__isnull=True), RATING)
    machines.sync_both()
    row = record_of(ENTRY_ENTITY, story.pk)
    assert (row["entry"]["rating"], row["module"]["row"]["review"]) == (8, "Ở đây")
    [closed] = Conflict.objects.filter(entity_id=story.pk)
    assert closed.closed_how == ConflictClosed.RESOLVED_THERE


def _two_versions(**there: Any) -> tuple[Entry, Conflict]:
    """Points and a tag here, other points and a review on the laptop."""
    story = make_fiction("Mèo")
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"] |= {"rating": 5, "updated_at": NOW - timedelta(days=1), **there}
    record["module"]["row"]["review"] = "Kia"
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    _put(story, _tag("Hay"))
    return story, hold(ENTRY_ENTITY, story.pk, record)


@pytest.mark.parametrize("side", list(Side))
def test_every_field_of_one_machine_is_exactly_the_button_of_that_machine(
    desktop: Path, side: Side
) -> None:
    story, conflict = _two_versions()
    here = record_of(ENTRY_ENTITY, story.pk)
    there = conflict.incoming_item()["record"]
    choices = picks(conflict)
    settle(conflict, *(choices if side is Side.THERE else ()))

    now = record_of(ENTRY_ENTITY, story.pk)
    conflict.refresh_from_db()
    [change] = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    assert str(change.base_rev) == conflict.incoming_item()["rev"]
    assert change.rev == now["entry"]["rev"]
    if side is Side.HERE:
        assert conflict.closed_how == ConflictClosed.KEPT_HERE
        assert {**now["entry"], "rev": 0} == {**here["entry"], "rev": 0}
        assert (now["module"], now["children"]) == (here["module"], here["children"])
    else:
        assert conflict.closed_how == ConflictClosed.TOOK_THERE
        assert now["entry"]["updated_at"] == NOW - timedelta(days=1)
        assert (now["entry"]["rating"], now["children"].get(TAGS)) == (5, None)
        assert now["module"]["row"]["review"] == there["module"]["row"]["review"]
    assert AppliedChange.objects.filter(entity_id=story.pk).exists() is (side is Side.THERE)


def test_a_version_this_app_cannot_read_can_still_be_kept(desktop: Path) -> None:
    story, conflict = _two_versions()
    spoiled = conflict.incoming_item()
    spoiled["record"]["entry"]["rating"] = "năm"
    Conflict.objects.filter(pk=conflict.pk).update(incoming=json.dumps(spoiled))
    before = snapshot()
    with pytest.raises(services.IncomingRefused):
        settle(conflict, RATING)
    assert snapshot() == before
    settle(conflict)
    assert Entry.objects.get(pk=story.pk).rating == 2


def test_picking_a_note_alone_keeps_the_current_decision(desktop: Path) -> None:
    """Two decisions of one day: the later one counts, and the lists differ by that alone."""
    account = make_account("Kênh")
    followed, unfollowed = (
        people.add_decision(account.pk, mode=PRIVATE, now=CHOSEN_AT, status=status, decided_on=DAY)
        for status in (FollowStatus.FOLLOWED, FollowStatus.UNFOLLOWED)
    )
    record = record_of(ENTRY_ENTITY, account.pk)
    rows = record["children"]["people.followdecision"]
    ids = {str(followed.pk): unfollowed.pk, str(unfollowed.pk): followed.pk}
    for row in rows:
        row["id"] = ids.get(str(row["id"]), row["id"])
    record["module"]["row"]["note"] = "Ghi chú kia"
    conflict = hold(ENTRY_ENTITY, account.pk, record)
    assert set(picks(conflict)) == {"people.account.note", "people.followdecision"}

    settle(conflict, "people.account.note")

    assert people_reads.get_account(account.pk, mode=PRIVATE).note == "Ghi chú kia"
    newest = FollowDecision.objects.filter(account_id=account.pk).first()
    assert newest is not None
    assert newest.status == FollowStatus.UNFOLLOWED


def test_a_name_picked_from_here_keeps_its_search_form(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm cũ")
    record = record_of(GROUP, group.pk)
    record["row"] |= {"name": "Nhóm kia", "normalized": "nhóm kia", "position": 7}
    vault.update_group(group.pk, mode=PRIVATE, name="Nhóm này", single_choice=False, position=0)
    settle(hold(GROUP, group.pk, record), f"{GROUP}.position")
    group.refresh_from_db()
    assert (group.name, group.normalized, group.position) == ("Nhóm này", "nhóm này", 7)


# --- the NSFW mark ---------------------------------------------------------------------------


def _marked(*, here: bool, there: bool) -> tuple[Entry, Conflict]:
    """A story with a picture; both machines edited it, and each has its own mark."""
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=here)
    add_media(story.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0)
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"] |= {"rating": 5, "nsfw": there}
    record["module"]["row"]["review"] = "Nhận xét CANARY-PRIVATE"
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    return story, hold(ENTRY_ENTITY, story.pk, record)


@pytest.mark.parametrize("there", [True, False])
@pytest.mark.parametrize("mark_from", list(Side))
def test_the_mark_chosen_decides_what_shows(desktop: Path, there: bool, mark_from: Side) -> None:
    story, conflict = _marked(here=not there, there=there)
    settle(conflict, REVIEW, *([MARK] if mark_from is Side.THERE else []))
    is_nsfw = there if mark_from is Side.THERE else not there
    row = Entry.objects.get(pk=story.pk)
    assert (row.nsfw, row.rating) == (is_nsfw, 2)
    shown = [] if is_nsfw else [story.pk]
    assert _found("Truyện") == shown
    assert [entry.pk for entry in vault_reads.list_entries(mode=PUBLIC)] == shown
    assert media_selectors.media_rows(mode=PUBLIC).exists() is not is_nsfw
    assert Chunk.objects.filter(page_id=story.pk).exists() is not is_nsfw


def test_a_new_mark_takes_the_story_out_of_the_other_collections(desktop: Path) -> None:
    story, conflict = _marked(here=False, there=True)
    leaving = [
        collection.add_item(make_collection(name).pk, mode=PRIVATE, entry_id=story.pk)
        for name in ("Một", "Hai")
    ]
    staying = leftover_item(make_collection("Bộ CANARY-PRIVATE", nsfw=True), story)
    assert settle(conflict, MARK) == ["Đã lấy mục này khỏi 2 bộ sưu tập."]
    assert list(CollectionItem.objects.all()) == [staying]
    for item in leaving:
        last = SyncChange.objects.filter(entity_id=item.pk).latest("id")
        assert last.operation == SyncOperation.TOMBSTONE


def test_a_mark_that_stays_asks_nothing_of_a_collection(desktop: Path) -> None:
    shelf = make_collection("Bộ CANARY-PRIVATE", nsfw=True)
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    collection.add_item(shelf.pk, mode=PRIVATE, entry_id=story.pk)
    record = record_of(ENTRY_ENTITY, shelf.pk)
    record["entry"] |= {"nsfw": False, "rating": 5}
    record["module"]["row"]["description"] = "Kia"
    assert settle(hold(ENTRY_ENTITY, shelf.pk, record), RATING) == []
    row = Collection.objects.get(pk=shelf.pk)
    assert (row.nsfw, row.rating, row.description) == (True, 5, "")
    assert CollectionItem.objects.count() == 1


@pytest.mark.parametrize("in_trash", [False, True])
def test_a_collection_with_items_keeps_its_mark(desktop: Path, in_trash: bool) -> None:
    """One in the trash here is live on the laptop: taken out by the choice, it would come back
    without its items."""
    shelf = make_collection("Bộ CANARY-PRIVATE")
    collection.add_item(shelf.pk, mode=PRIVATE, entry_id=make_fiction().pk)
    record = record_of(ENTRY_ENTITY, shelf.pk)
    record["entry"] |= {"nsfw": True, "rating": 5}
    if in_trash:
        vault.trash_entry(shelf.pk, mode=PRIVATE, now=T0)
    chosen = [MARK, "vault.entry.deleted_at"] if in_trash else [MARK]
    _refused(
        hold(ENTRY_ENTITY, shelf.pk, record), *chosen,
        says="Lấy hết các mục ra trước khi đổi dấu NSFW của bộ sưu tập.",
    )  # fmt: skip
    assert CollectionItem.objects.count() == 1


# --- the modules' own rules on a mixed version -------------------------------------------------


def test_two_tags_of_a_single_choice_group_are_refused(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    first, second = _tag("Vui", group), _tag("Buồn", group)
    story = make_fiction()
    _put(story, first)
    _put(story, second)
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"]["rating"] = 5
    vault.untag_entry(story.pk, second, mode=PRIVATE, now=T0)
    vault.update_group(group.pk, mode=PRIVATE, name="Nhóm thử", single_choice=True, position=0)
    conflict = hold(ENTRY_ENTITY, story.pk, record)
    _refused(conflict, TAGS, says=vault.OneTagPerGroup.public_message)
    settle(conflict, RATING)  # the tags here stay: nothing to refuse
    assert _tags(story) == {first}


def _group_with_two_tags_on(story: Entry) -> TagGroup:
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    for name in ("Vui", "Buồn"):
        _put(story, _tag(name, group))
    return group


def _group_made_single_there(group: TagGroup) -> Conflict:
    record = record_of(GROUP, group.pk)
    record["row"] |= {"single_choice": True, "position": 7}
    return hold(GROUP, group.pk, record)


def test_a_group_whose_entries_have_two_tags_cannot_become_single_choice(desktop: Path) -> None:
    conflict = _group_made_single_there(_group_with_two_tags_on(make_fiction()))
    _refused(conflict, f"{GROUP}.single_choice", says=vault.GroupHasMultiTagEntries.public_message)
    settle(conflict, f"{GROUP}.position")


@pytest.mark.parametrize("hidden_has_two", [False, True])
def test_without_the_pin_a_hidden_entry_with_two_tags_changes_no_answer(
    desktop: Path, hidden_has_two: bool
) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    first, second = _tag("Vui", group), _tag("Buồn", group)
    _put(make_fiction("Truyện thường"), first)
    _put(make_fiction("Truyện thường khác"), second)
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    _put(hidden, first)
    if hidden_has_two:
        _put(hidden, second)
    position_here = group.position
    settle(_group_made_single_there(group), f"{GROUP}.single_choice", mode=PUBLIC)
    group.refresh_from_db()
    assert (group.single_choice, group.position) == (True, position_here)


@pytest.mark.parametrize("hidden_has_two", [False, True])
def test_without_the_pin_the_refusal_of_a_group_is_the_same_with_a_hidden_entry(
    desktop: Path, hidden_has_two: bool
) -> None:
    group = _group_with_two_tags_on(make_fiction("Truyện thường"))
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    if hidden_has_two:
        for tag in Tag.objects.filter(group=group):
            _put(hidden, tag.pk)
    _refused(
        _group_made_single_there(group), f"{GROUP}.single_choice", mode=PUBLIC,
        says=vault.GroupHasMultiTagEntries.public_message,
    )  # fmt: skip


def test_a_wallet_cannot_start_after_its_first_entry(desktop: Path) -> None:
    wallet = make_wallet(opened_on=date(2026, 12, 1))
    book(wallet, make_category(), "45000", occurred_on=date(2026, 12, 5))
    record = record_of(ENTRY_ENTITY, wallet.pk)
    record["module"]["row"] |= {"opened_on": date(2026, 12, 9), "note": "Kia"}
    conflict = hold(ENTRY_ENTITY, wallet.pk, record)
    _refused(
        conflict, "finance.wallet.currency_id", says=finance.WalletStartAfterEntries.public_message
    )
    settle(conflict, "finance.wallet.note")
    assert Wallet.objects.get(pk=wallet.pk).opened_on == date(2026, 12, 1)


def test_the_currency_of_a_wallet_stays(desktop: Path) -> None:
    wallet = make_wallet()
    record = record_of(ENTRY_ENTITY, wallet.pk)
    record["module"]["row"] |= {"currency_id": currency_id("USD"), "note": "Kia"}
    _refused(
        hold(ENTRY_ENTITY, wallet.pk, record), "finance.wallet.currency_id",
        says=finance.WalletCurrencyFixed.public_message,
    )  # fmt: skip


def test_a_wallet_in_the_trash_here_keeps_its_first_day(desktop: Path) -> None:
    wallet = make_wallet()
    record = record_of(ENTRY_ENTITY, wallet.pk)
    record["module"]["row"]["note"] = "Kia"
    vault.trash_entry(wallet.pk, mode=PRIVATE, now=T0)
    settle(hold(ENTRY_ENTITY, wallet.pk, record), "finance.wallet.note")
    row = Wallet.objects.get(pk=wallet.pk)
    assert (row.note, row.deleted_at) == ("Kia", T0)


def _moved_there(entry: LedgerEntry, wallet: Wallet, day: date) -> Conflict:
    record = record_of(LEDGER, entry.pk)
    record["row"] |= {"wallet_id": wallet.pk, "occurred_on": day}
    return hold(LEDGER, entry.pk, record)


def test_a_day_from_here_before_the_wallet_from_there_starts_is_refused(desktop: Path) -> None:
    old = make_wallet("Ví một", opened_on=date(2026, 12, 1))
    young = make_wallet("Ví hai", opened_on=date(2026, 12, 10))
    entry = book(old, make_category(), "45000", occurred_on=date(2026, 12, 5))
    conflict = _moved_there(entry, young, date(2026, 12, 11))
    _refused(conflict, f"{LEDGER}.flow", says=finance.LedgerBeforeWalletStart.public_message)


@pytest.mark.parametrize("closed", ["Ví một", "Ví hai"])
def test_an_entry_of_a_wallet_closed_here_stays_as_it_is(desktop: Path, closed: str) -> None:
    """Closed since: neither moved out of it nor into it."""
    wallets = {name: make_wallet(name) for name in ("Ví một", "Ví hai")}
    entry = book(wallets["Ví một"], make_category(), "45000", occurred_on=DAY)
    conflict = _moved_there(entry, wallets["Ví hai"], date(2026, 12, 14))
    finance.update_wallet(
        wallets[closed].pk, mode=PRIVATE, now=FINANCE_NOW, changes={"closed": True}
    )
    _refused(conflict, f"{LEDGER}.flow", says=finance.WalletClosed.public_message)


def test_the_amounts_of_a_transfer_are_read_in_the_wallets_chosen(desktop: Path) -> None:
    """The cents are near the limit: read as whole dollars they would be over it."""
    dong, dollar = make_wallet("Ví một"), make_wallet("Ví hai", currency_id=currency_id("USD"))
    entry = transfer(dong, dollar, "250000", to_amount="10.05", occurred_on=DAY)
    record = record_of(LEDGER, entry.pk)
    cents = AMOUNT_LIMIT // 10
    record["row"] |= {"to_amount": cents, "note": "Kia"}
    settle(hold(LEDGER, entry.pk, record), f"{LEDGER}.flow")
    entry.refresh_from_db()
    assert (entry.amount, entry.to_amount, entry.note) == (250_000, cents, FINANCE_NOTE)


def test_a_category_under_a_child_of_another_is_refused(desktop: Path) -> None:
    top, other = make_category("Một"), make_category("Hai")
    record = record_of(CATEGORY, other.pk)
    record["row"] |= {"parent_id": top.pk, "name": "Kia", "normalized": "kia"}
    finance.update_category(top.pk, changes={"parent": make_category("Ba").pk})
    conflict = hold(CATEGORY, other.pk, record)
    _refused(conflict, f"{CATEGORY}.parent_id", says=finance.InvalidCategoryParent.public_message)
    settle(conflict, f"{CATEGORY}.name")
    row = Category.objects.get(pk=other.pk)
    assert (row.name, row.normalized, row.parent_id) == ("Kia", "kia", None)


def test_an_rss_address_already_there_is_refused(desktop: Path) -> None:
    taken = "https://nguon-khac.test/rss"
    make_source(url=taken, name="Nguồn khác")
    source = make_source(url="https://nguon.test/rss")
    record = record_of(ENTRY_ENTITY, source.pk)
    record["module"]["row"]["url"] = taken
    record["entry"]["rating"] = 5
    conflict = hold(ENTRY_ENTITY, source.pk, record)
    _refused(conflict, "feed.source.url", says=feed.SourceExists.public_message)
    settle(conflict, RATING)


def test_an_address_two_sources_already_share_is_no_reason_to_refuse(desktop: Path) -> None:
    """Two machines can each add it; only a new address is asked about."""
    source, twin = (make_source(url=f"https://nguon-{i}.test/rss") for i in range(2))
    type(twin).objects.filter(pk=twin.pk).update(url=source.url)
    record = record_of(ENTRY_ENTITY, source.pk)
    record["entry"] |= {"rating": 5, "favorite": True}
    settle(hold(ENTRY_ENTITY, source.pk, record), RATING)
    assert Entry.objects.get(pk=source.pk).rating == 5


# --- links and clashes, as for the button of the other machine -----------------------------------


def test_a_tag_deleted_here_is_left_out(desktop: Path) -> None:
    story, kept, gone = make_fiction(), _tag("Vui"), _tag("Buồn")
    _put(story, kept)
    _put(story, gone)
    record = record_of(ENTRY_ENTITY, story.pk)
    record["entry"]["rating"] = 5
    vault.delete_tag(gone, mode=PRIVATE)
    settle(hold(ENTRY_ENTITY, story.pk, record), TAGS)
    assert (_tags(story), Entry.objects.get(pk=story.pk).rating) == ({kept}, None)


def _film_from(story_id: UUID) -> Conflict:
    film = make_film()
    record = record_of(ENTRY_ENTITY, film.pk)
    record["module"]["row"]["adapted_from_id"] = story_id
    record["entry"]["rating"] = 5
    return hold(ENTRY_ENTITY, film.pk, record)


def test_a_link_deleted_here_is_emptied(desktop: Path) -> None:
    story = make_fiction()
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    other = make_fiction("Truyện khác")
    conflict = _film_from(story.pk)
    update_film(conflict.entity_id, mode=PRIVATE, now=T0, changes={"adapted_from": other.pk})
    settle(conflict, "film.film.adapted_from_id")
    row = record_of(ENTRY_ENTITY, conflict.entity_id)
    assert (row["module"]["row"]["adapted_from_id"], row["entry"]["rating"]) == (None, None)


def test_a_link_not_here_is_refused_as_for_the_other_button(desktop: Path) -> None:
    conflict = _film_from(UUID(int=7))
    before = snapshot()
    with pytest.raises(services.TakeMissingLink):
        settle(conflict, "film.film.adapted_from_id")
    assert snapshot() == before
    settle(conflict, RATING)  # that link stays out: ours is chosen


def test_a_clash_is_refused_as_for_the_other_button(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm cũ")
    record = record_of(GROUP, group.pk)
    taken = vault.create_group(mode=PRIVATE, name="Nhóm đã có")
    record["row"] |= {"name": taken.name, "normalized": taken.normalized, "position": 7}
    conflict = hold(GROUP, group.pk, record)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeClash):
        settle(conflict, f"{GROUP}.name")
    assert (snapshot(), SyncChange.objects.count()) == before


def test_a_refusal_after_the_mark_was_followed_undoes_that_too(desktop: Path) -> None:
    """The items are already out when the write meets the clash."""
    make_account("Kênh khác", external_id="7")
    account = make_account("Kênh CANARY-PRIVATE", external_id="8")
    collection.add_item(make_collection().pk, mode=PRIVATE, entry_id=account.pk)
    record = record_of(ENTRY_ENTITY, account.pk)
    record["entry"] |= {"nsfw": True, "rating": 5}
    record["module"]["row"]["external_id"] = "7"
    conflict = hold(ENTRY_ENTITY, account.pk, record)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.TakeClash):
        settle(conflict, MARK, "people.account.platform_id")
    assert (snapshot(), SyncChange.objects.count()) == before


# --- fields that say something only together --------------------------------------------------


def test_fields_that_go_together_come_from_one_machine(desktop: Path) -> None:
    person, work = make_person(), make_film()
    credit = people.add_credit(work.pk, mode=PRIVATE, person_id=person.pk, role="actor",
                               character="Mèo")  # fmt: skip
    record = record_of("people.credit", credit.pk)
    record["row"] |= {"role": "director", "character": "", "position": 9}
    settle(hold("people.credit", credit.pk, record), "people.credit.position")
    row = Credit.objects.get(pk=credit.pk)
    assert (row.role, row.character, row.position) == ("actor", "Mèo", 9)


def test_a_place_keeps_its_two_coordinates_together(desktop: Path) -> None:
    place = make_place(coordinates="10.772300, 106.698000")
    record = record_of(ENTRY_ENTITY, place.pk)
    record["module"]["row"] |= {"latitude": "11.000000", "longitude": "107.000000",
                                "review": "Kia"}  # fmt: skip
    settle(hold(ENTRY_ENTITY, place.pk, record), "location.place.latitude")
    row = record_of(ENTRY_ENTITY, place.pk)["module"]["row"]
    assert (float(row["latitude"]), float(row["longitude"]), row["review"]) == (11, 107, "")


# --- a stale page ------------------------------------------------------------------------------


def _edit_here(story: Entry, conflict: Conflict) -> None:
    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=T0)


def _mark_here(story: Entry, conflict: Conflict) -> None:
    Entry.objects.filter(pk=story.pk).update(nsfw=True)  # as sync does: no new rev


def _newer_there(story: Entry, conflict: Conflict) -> None:
    incoming = conflict.incoming_item()
    incoming["rev"] = str(UUID(int=9))
    Conflict.objects.filter(pk=conflict.pk).update(incoming=json.dumps(incoming))


def _close(story: Entry, conflict: Conflict) -> None:
    services.keep_here(conflict.pk, mode=PRIVATE, seen=seen(conflict), now=NOW)


@pytest.mark.parametrize("change", [_edit_here, _mark_here, _newer_there, _close])
def test_what_changed_since_the_page_is_refused(
    desktop: Path, change: Callable[[Entry, Conflict], None]
) -> None:
    story, conflict = _two_versions()
    was_seen, chosen = seen(conflict), {**picks(conflict), RATING: Side.THERE}
    change(story, conflict)
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.ConflictStale):
        services.resolve_by_field(conflict.pk, mode=PRIVATE, seen=was_seen, picks=chosen, now=NOW)
    assert (snapshot(), SyncChange.objects.count()) == before


@pytest.mark.parametrize("wrong", ["one missing", "one too many", "none", "the moment"])
def test_the_form_says_a_side_for_every_choice_and_no_other(desktop: Path, wrong: str) -> None:
    _, conflict = _two_versions()
    chosen = {**picks(conflict), RATING: Side.THERE}
    if wrong == "one missing":
        chosen.pop(REVIEW)
    elif wrong == "none":
        chosen = {}
    else:
        extra = "vault.entry.updated_at" if wrong == "the moment" else "vault.entry.favorite"
        chosen[extra] = Side.HERE
    before = snapshot(), SyncChange.objects.count()
    with pytest.raises(services.ConflictStale):
        services.resolve_by_field(
            conflict.pk, mode=PRIVATE, seen=seen(conflict), picks=chosen, now=NOW
        )
    assert (snapshot(), SyncChange.objects.count()) == before
    conflict.refresh_from_db()
    assert conflict.closed_at is None


@pytest.mark.parametrize("absent", ["here", "there"])
def test_a_record_that_only_one_machine_has_is_not_chosen_by_field(
    desktop: Path, absent: str
) -> None:
    story = make_fiction()
    record = record_of(ENTRY_ENTITY, story.pk)
    if absent == "here":
        Entry.objects.filter(pk=story.pk).delete()
    conflict = hold(ENTRY_ENTITY, story.pk, record if absent == "here" else None)
    for chosen in (picks(conflict), {}):
        with pytest.raises(services.ConflictStale):
            services.resolve_by_field(
                conflict.pk, mode=PRIVATE, seen=seen(conflict), picks=chosen, now=NOW
            )
    assert Entry.objects.filter(pk=story.pk).exists() is (absent == "there")


def test_no_value_reaches_a_log(desktop: Path, caplog: pytest.LogCaptureFixture) -> None:
    _, conflict = _marked(here=True, there=False)
    with caplog.at_level(logging.DEBUG):
        settle(conflict, REVIEW)
    assert str(conflict.pk) in caplog.text
    assert "CANARY" not in caplog.text


def test_a_flow_of_the_other_kind_comes_with_its_category(desktop: Path) -> None:
    wallet = make_wallet()
    entry = book(wallet, make_category(), "45000", occurred_on=DAY)
    income = make_category("Lương", flow=CategoryFlow.INCOME)
    record = record_of(LEDGER, entry.pk)
    record["row"] |= {"flow": "income", "category_id": income.pk, "note": "Kia"}
    settle(hold(LEDGER, entry.pk, record), f"{LEDGER}.flow")
    entry.refresh_from_db()
    assert (entry.flow, entry.category_id, entry.note) == ("income", income.pk, FINANCE_NOTE)


def test_picking_the_other_machines_amount_takes_its_not_duplicate_mark(desktop: Path) -> None:
    wallet = make_wallet()
    entry = book(wallet, make_category(), "45000", occurred_on=DAY)
    record = record_of(LEDGER, entry.pk)
    record["row"] |= {"amount": 46_000, "not_duplicate": True, "note": "Kia"}
    settle(hold(LEDGER, entry.pk, record), f"{LEDGER}.flow")
    entry.refresh_from_db()
    assert (entry.amount, entry.not_duplicate, entry.note) == (46_000, True, FINANCE_NOTE)

    # Choosing the other machine's amount also clears a local mark when the other has none.
    cleared = record_of(LEDGER, entry.pk)
    cleared["row"] |= {"amount": 47_000, "not_duplicate": False, "note": "Khác"}
    settle(hold(LEDGER, entry.pk, cleared), f"{LEDGER}.flow")
    entry.refresh_from_db()
    assert (entry.amount, entry.not_duplicate, entry.note) == (47_000, False, FINANCE_NOTE)


@pytest.mark.django_db(transaction=True)
def test_two_machines_changing_place_last_visited_on_make_one_choice_with_formatted_dates(
    machines: TwoMachines,
) -> None:
    place = make_place("Quán hai máy", now=T0, last_visited_on="2020")
    machines.sync_both()
    location.update_place(place.pk, mode=PRIVATE, now=T0, changes={"last_visited_on": "05/2024"})
    machines.on("desktop")
    location.update_place(place.pk, mode=PRIVATE, now=T0, changes={"last_visited_on": "12/06/2025"})
    machines.on("laptop")
    machines.sync_both()

    conflict = Conflict.objects.get(closed_at__isnull=True)
    detail = detail_of(conflict)
    assert set(picks(conflict)) == {"location.place.last_visited_on"}
    [visit_row] = [row for row in detail.rows if row.choice == "location.place.last_visited_on"]
    assert visit_row.field == "Ghé gần nhất"
    assert (visit_row.here, visit_row.there) == ("12/06/2025", "05/2024")

    assert settle(conflict, "location.place.last_visited_on") == []
    desktop_rev = Entry.objects.get(pk=place.pk).rev
    assert location_reads.get_place(place.pk, mode=PRIVATE).last_visited_on == "2024-05"
    assert not Conflict.objects.filter(entity_id=place.pk, closed_at__isnull=True).exists()

    machines.sync_both()
    assert location_reads.get_place(place.pk, mode=PRIVATE).last_visited_on == "2024-05"
    assert Entry.objects.get(pk=place.pk).rev == desktop_rev
    assert not Conflict.objects.filter(entity_id=place.pk, closed_at__isnull=True).exists()

    machines.on("desktop")
    assert Entry.objects.get(pk=place.pk).rev == desktop_rev
    assert not Conflict.objects.filter(entity_id=place.pk, closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
def test_two_machines_changing_place_price_make_one_choice_for_all_three_columns(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    from apps.vault.models import Currency

    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    vault.load_reference_data()
    machines = TwoMachines(settings.DATA_DIR)

    usd = Currency.objects.get(code="USD")
    vnd = Currency.objects.get(code="VND")
    place = make_place("Quán hai máy giá", now=T0, price="45.000")
    machines.sync_both()

    location.update_place(
        place.pk, mode=PRIVATE, now=T0, changes={"price": "12.34", "currency": usd.pk}
    )
    machines.on("desktop")
    location.update_place(
        place.pk, mode=PRIVATE, now=T0, changes={"price": "50.000 - 80.000", "currency": vnd.pk}
    )
    machines.on("laptop")
    machines.sync_both()

    conflict = Conflict.objects.get(closed_at__isnull=True)
    detail = detail_of(conflict)
    assert set(picks(conflict)) == {"location.place.price_low"}
    by_field = {row.field: row for row in detail.rows if row.choice == "location.place.price_low"}
    assert set(by_field) == {"Giá thấp nhất", "Giá cao nhất", "Tiền tệ"}
    assert (by_field["Giá thấp nhất"].here, by_field["Giá thấp nhất"].there) == (
        "50000 VND",
        "12.34 USD",
    )
    assert (by_field["Giá cao nhất"].here, by_field["Giá cao nhất"].there) == ("80000 VND", "—")

    assert settle(conflict, "location.place.price_low") == []
    settled = location_reads.get_place(place.pk, mode=PRIVATE)
    assert (settled.price_low, settled.price_high, settled.currency_id) == (1_234, None, usd.pk)
    assert not Conflict.objects.filter(entity_id=place.pk, closed_at__isnull=True).exists()

    machines.sync_both()
    laptop_row = location_reads.get_place(place.pk, mode=PRIVATE)
    assert (laptop_row.price_low, laptop_row.price_high, laptop_row.currency_id) == (
        1_234,
        None,
        usd.pk,
    )
    machines.on("desktop")
    desktop_row = location_reads.get_place(place.pk, mode=PRIVATE)
    assert (desktop_row.price_low, desktop_row.price_high, desktop_row.currency_id) == (
        1_234,
        None,
        usd.pk,
    )


@pytest.mark.django_db(transaction=True)
def test_two_machines_changing_person_relationships_make_one_choice(
    machines: TwoMachines,
) -> None:
    person = make_person(
        "Trần Thị B",
        role=PersonRole.ACQUAINTANCE,
        details=people.PersonDetails(relationships=[RelationshipKind.FRIEND]),
    )
    machines.sync_both()
    people.update_person(
        person.pk,
        mode=PRIVATE,
        now=T0,
        changes={"relationships": [RelationshipKind.FAMILY, RelationshipKind.OTHER]},
    )
    machines.on("desktop")
    people.update_person(
        person.pk,
        mode=PRIVATE,
        now=T0,
        changes={"relationships": [RelationshipKind.FRIEND, RelationshipKind.COLLEAGUE]},
    )
    machines.on("laptop")
    machines.sync_both()

    conflict = Conflict.objects.get(closed_at__isnull=True)
    detail = detail_of(conflict)
    assert set(picks(conflict)) == {"people.personrelationship"}
    [row] = [r for r in detail.rows if r.choice == "people.personrelationship"]
    assert row.field == "Quan hệ với tôi"
    assert "Gia đình" in row.there
    assert "Đồng nghiệp" in row.here

    assert settle(conflict, "people.personrelationship") == []
    desktop_rev = Entry.objects.get(pk=person.pk).rev
    loaded = people_reads.get_person(person.pk, mode=PRIVATE)
    assert people_reads.relationship_kinds(loaded) == [
        RelationshipKind.FAMILY,
        RelationshipKind.OTHER,
    ]
    assert not Conflict.objects.filter(entity_id=person.pk, closed_at__isnull=True).exists()

    machines.sync_both()
    assert people_reads.relationship_kinds(people_reads.get_person(person.pk, mode=PRIVATE)) == [
        RelationshipKind.FAMILY,
        RelationshipKind.OTHER,
    ]
    assert Entry.objects.get(pk=person.pk).rev == desktop_rev
    assert not Conflict.objects.filter(entity_id=person.pk, closed_at__isnull=True).exists()

    machines.on("desktop")
    assert Entry.objects.get(pk=person.pk).rev == desktop_rev
    assert not Conflict.objects.filter(entity_id=person.pk, closed_at__isnull=True).exists()


@pytest.mark.parametrize(
    ("changes", "pick"),
    [
        ({"relationships": [RelationshipKind.FRIEND]}, "people.personrelationship"),
        ({"relationship_note": "anh họ"}, "people.person.relationship_note"),
        ({"lost_contact": True}, "people.person.lost_contact"),
    ],
)
def test_mixing_me_role_with_any_relationship_field_is_refused(
    desktop: Path, changes: dict[str, object], pick: str
) -> None:
    person = make_person("Người thử", role=PersonRole.ACQUAINTANCE)
    people.update_person(person.pk, mode=PRIVATE, now=T0, changes=changes)
    there = record_of(ENTRY_ENTITY, person.pk)
    # Here: cleared and made "Chính tôi"; there: has the relationship field.
    people.update_person(
        person.pk,
        mode=PRIVATE,
        now=CHOSEN_AT,
        changes={
            "role": PersonRole.ME,
            "relationships": [],
            "relationship_note": "",
            "lost_contact": False,
        },
    )
    conflict = hold(ENTRY_ENTITY, person.pk, there)
    _refused(conflict, pick, says=people.MeHasNoRelationship.public_message)

    # The reverse: here has the relationship field, taking only `role="me"` from there is refused.
    there_me = record_of(ENTRY_ENTITY, person.pk)
    conflict.delete()
    people.update_person(
        person.pk,
        mode=PRIVATE,
        now=CHOSEN_AT,
        changes={"role": PersonRole.ACQUAINTANCE, **changes},
    )
    reverse = hold(ENTRY_ENTITY, person.pk, there_me)
    _refused(reverse, "people.person.role", says=people.MeHasNoRelationship.public_message)


@pytest.mark.parametrize("choice", ["keep_trashed", "take_main"])
def test_one_machine_trashes_picture_while_other_makes_it_main_settles_either_way(
    desktop: Path, choice: str
) -> None:
    from apps.media import services as media_services
    from apps.media.tests.factories import picture_bytes

    story = make_fiction("Truyện xung đột ảnh")
    [first, photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="blue"))],
        now=T0,
    )
    assert first.is_primary
    assert not photo.is_primary
    # Laptop makes `photo` main while desktop trashes `photo`.
    media_services.set_primary(first.pk, mode=PRIVATE, primary=False)
    there = record_of("media.media", photo.pk)
    there["row"] |= {"is_primary": True, "deleted_at": None}
    media_services.trash_media(photo.pk, mode=PRIVATE, now=T0)
    conflict = hold("media.media", photo.pk, there)

    # One grouped choice prevents mixing trashed + main on the page.
    assert set(picks(conflict)) == {"media.media.is_primary"}
    with pytest.raises(services.ConflictStale) as mixed_pick:
        services.resolve_by_field(
            conflict.pk,
            mode=PRIVATE,
            seen=seen(conflict),
            picks={"media.media.is_primary": Side.THERE, "media.media.deleted_at": Side.HERE},
            now=CHOSEN_AT,
        )
    assert mixed_pick.value.public_message == services.ConflictStale.public_message

    if choice == "keep_trashed":
        settle(conflict)
        photo.refresh_from_db()
        assert (photo.is_primary, photo.deleted_at) == (False, T0)
    else:
        settle(conflict, "media.media.is_primary")
        photo.refresh_from_db()
        assert (photo.is_primary, photo.deleted_at) == (True, None)

    # A mixed record carrying both is_primary=True and deleted_at is refused with a text.
    bad = record_of("media.media", photo.pk)
    bad["row"] |= {"is_primary": True, "deleted_at": T0}
    bad_conflict = hold("media.media", photo.pk, bad)
    with pytest.raises(services.IncomingRefused) as refused:
        services.take_there(bad_conflict.pk, mode=PRIVATE, seen=seen(bad_conflict), now=CHOSEN_AT)
    assert refused.value.public_message == services.IncomingRefused.public_message


def test_picking_media_caption_and_primary_separately_keeps_both(desktop: Path) -> None:
    from apps.media import services as media_services
    from apps.media.tests.factories import picture_bytes

    story = make_fiction("Truyện chọn chú thích và ảnh chính")
    [first, photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="blue"))],
        caption="Ban đầu",
        now=T0,
    )
    media_services.set_primary(first.pk, mode=PRIVATE, primary=False)
    there = record_of("media.media", photo.pk)
    there["row"] |= {"is_primary": True, "caption": "Ban đầu"}
    media_services.update_media(photo.pk, mode=PRIVATE, changes={"caption": "Góc cửa sổ"})
    conflict = hold("media.media", photo.pk, there)

    assert set(picks(conflict)) == {"media.media.caption", "media.media.is_primary"}
    settle(conflict, "media.media.is_primary")
    photo.refresh_from_db()
    assert (photo.caption, photo.is_primary) == ("Góc cửa sổ", True)
