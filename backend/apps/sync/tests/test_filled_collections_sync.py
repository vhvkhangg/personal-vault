"""The conditions of a self-filling collection on two machines: one value, the first JSON column of
a synced record (docs/modules/small-gaps.md → 3. Collections)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pytest_django.fixtures import Settings

from apps.collection import selectors, services
from apps.collection.models import Collection
from apps.collection.rules import RULE_UNREADABLE
from apps.collection.tests.factories import make_collection, make_filled
from apps.fiction.tests.factories import make_fiction
from apps.sync import records
from apps.sync import selectors as sync_reads
from apps.sync import services as sync
from apps.sync.comparison import ComparisonRow, choices_of
from apps.sync.models import Conflict
from apps.sync.old_versions import OldVersion, State, old_version
from apps.sync.services import Side
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.held import PRIVATE, PUBLIC, detail_of, hold, record_of, settle
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Tag
from shared.plain_json import encode

FICTION, FILM = "fiction.fiction", "film.film"
RULE = "collection.collection.rule"


@pytest.fixture
def machines(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> TwoMachines:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    return TwoMachines(settings.DATA_DIR)


def _rule_row(rows: list[ComparisonRow]) -> ComparisonRow:
    [row] = [row for row in rows if row.field == "Điều kiện"]
    return row


def _rule(row: Collection) -> dict[str, Any]:
    assert isinstance(row.rule, dict)
    return row.rule


def _plain(value: object) -> Any:
    return json.loads(json.dumps(value, default=encode))


def _new_tag(name: str) -> Tag:
    group = vault.create_group(mode=PRIVATE, name=f"Nhóm {name}")  # the seeded ones may be gone
    return vault.create_tag(group.pk, mode=PRIVATE, name=name)


def _name(tag: Tag) -> str:
    return Tag.objects.get(pk=tag.pk).name


def _backup() -> sync.OpenBackup:
    return sync.OpenBackup(
        name="desktop-20261220-081532.bak.age",
        local_time=datetime(2026, 12, 20, 8, 15, 32),
        records={(kind, pk): _plain(record) for kind, pk, record in records.every_record()},
    )


def _take(then: sync.OpenBackup, shown: OldVersion, pk: UUID) -> None:
    """The old side of every row, from the page as it was opened."""
    assert shown.rev is not None
    sync.take_back(
        then, ENTRY_ENTITY, pk,
        picks=dict.fromkeys(choices_of(shown.rows), Side.THERE),
        seen=sync.SeenNow(rev=shown.rev, nsfw=False, lost=shown.lost_links),
        mode=PRIVATE, still_private=lambda: True, now=NOW,
    )  # fmt: skip


@pytest.mark.django_db(transaction=True)
def test_a_rule_travels_both_ways_and_each_machine_works_out_its_members(
    machines: TwoMachines,
) -> None:
    make_fiction("Truyện A")
    row = make_filled({"kinds": [FICTION]})
    by_hand = make_collection("Bằng tay")
    machines.sync_both()

    assert machines.playing == "laptop"
    received = Collection.objects.get(pk=row.pk)
    assert received.rule == row.rule
    assert [i.entry.name for i in selectors.list_items(row.pk, mode=PUBLIC)] == ["Truyện A"]
    assert Collection.objects.filter(rule__isnull=True).get().pk == by_hand.pk  # SQL null
    changed = services.update_collection(
        row.pk, mode=PUBLIC, now=NOW, changes={"rule": {"kinds": [FILM], "order": "newest"}}
    )
    machines.sync_both()

    assert machines.playing == "desktop"
    assert Collection.objects.get(pk=row.pk).rule == changed.rule
    assert selectors.list_items(row.pk, mode=PUBLIC) == []
    assert not Conflict.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_two_new_rules_make_a_conflict(machines: TwoMachines) -> None:
    row = make_filled({"kinds": [FICTION]})
    machines.sync_both()
    services.update_collection(row.pk, mode=PUBLIC, now=NOW, changes={"rule": {"rating_from": 8}})
    machines.on("desktop")
    services.update_collection(row.pk, mode=PUBLIC, now=NOW, changes={"rule": {"favorite": True}})
    machines.sync_both()
    shown = _rule_row(detail_of(Conflict.objects.get(), mode=PUBLIC).rows)
    assert (shown.here, shown.there, shown.choice) == ("từ 8 điểm", "★", RULE)


@pytest.mark.django_db
def test_a_conflict_says_both_rules_in_words_and_takes_the_chosen_one() -> None:
    row = make_filled({"kinds": [FICTION], "rating_from": 8})
    there = record_of(ENTRY_ENTITY, row.pk)
    there["module"]["row"]["rule"] = {**_rule(row), "kinds": [FILM], "order": "rating"}
    there["module"]["row"]["description"] = "Của laptop"
    conflict = hold(ENTRY_ENTITY, row.pk, there)
    shown = _rule_row(detail_of(conflict).rows)
    assert (shown.here, shown.there) == (
        "Truyện · từ 8 điểm", "Phim · từ 8 điểm · xếp theo Điểm cao trước",
    )  # fmt: skip
    assert (shown.differs, shown.choice, shown.follows) == (True, RULE, "")
    settle(conflict, RULE)
    saved = Collection.objects.get(pk=row.pk)
    assert (saved.rule, saved.description) == (there["module"]["row"]["rule"], "")


@pytest.mark.django_db
def test_the_order_of_the_keys_is_no_difference() -> None:
    row = make_filled({"kinds": [FICTION], "rating_from": 8})
    there = record_of(ENTRY_ENTITY, row.pk)
    there["module"]["row"]["rule"] = dict(reversed(_rule(row).items()))
    there["module"]["row"]["description"] = "Của laptop"
    rows = detail_of(hold(ENTRY_ENTITY, row.pk, there)).rows
    assert (_rule_row(rows).differs, _rule_row(rows).choice) == (False, "")


@pytest.mark.django_db
def test_rules_with_the_same_words_still_differ() -> None:
    """Two tags that are gone read alike; the owner must still be asked."""
    row = make_filled({"tags": [str(Tag.objects.earliest("id").pk)]})
    here, there = ("01a21afd-4d77-7357-b526-cc329088ca31", "01a21afd-4d77-7357-b526-cc329088ca32")
    Collection.objects.filter(pk=row.pk).update(rule={**_rule(row), "tags": [here]})
    record = record_of(ENTRY_ENTITY, row.pk)
    record["module"]["row"]["rule"] = {**_rule(row), "tags": [there]}
    shown = _rule_row(detail_of(hold(ENTRY_ENTITY, row.pk, record)).rows)
    assert (shown.here, shown.there) == (here, there)  # as an entry's tags that are not here
    assert (shown.differs, shown.choice) == (True, RULE)


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["tags", "without_tags"])
@pytest.mark.parametrize("side", ["here", "there", "deleted there"])
def test_a_conflict_names_no_tag_of_nsfw_entries_without_the_pin(key: str, side: str) -> None:
    """Hidden whichever version names the tag, like the conflict of an entry that has it."""
    tag = _new_tag("Tag CANARY-PRIVATE")
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    row = make_filled({"kinds": [FICTION]})
    there = record_of(ENTRY_ENTITY, row.pk)
    naming = {**_rule(row), key: [str(tag.pk)]}
    if side == "there":
        there["module"]["row"]["rule"] = naming
    else:
        Collection.objects.filter(pk=row.pk).update(rule=naming)
    conflict = hold(ENTRY_ENTITY, row.pk, None if side == "deleted there" else there)

    assert sync_reads.conflict_detail(conflict.pk, mode=PUBLIC) is None
    assert not sync_reads.list_conflicts(mode=PUBLIC).exists()
    assert sync_reads.open_conflicts_seen(mode=PUBLIC) == (0, True)
    shown = _rule_row(detail_of(conflict).rows)
    assert "Tag CANARY-PRIVATE" in (shown.there if side == "there" else shown.here)


@pytest.mark.django_db
def test_a_conflict_about_a_tag_the_mode_sees_shows_without_the_pin() -> None:
    row = make_filled({"kinds": [FICTION]})
    there = record_of(ENTRY_ENTITY, row.pk)
    there["module"]["row"]["rule"] = {**_rule(row), "tags": [str(_new_tag("Buồn").pk)]}
    shown = _rule_row(detail_of(hold(ENTRY_ENTITY, row.pk, there), mode=PUBLIC).rows)
    assert (shown.here, shown.there) == ("Truyện", "Truyện · Buồn")


@pytest.mark.django_db
def test_a_rule_that_cannot_be_read_names_nothing_and_breaks_no_page() -> None:
    tag = _new_tag("Buồn")
    row = make_filled({"tags": [str(tag.pk)]})
    newer = {**_rule(row), "years": [2026]}
    Collection.objects.filter(pk=row.pk).update(rule=newer)
    then = _backup()
    vault.delete_tag(tag.pk, mode=PRIVATE)
    services.update_collection(row.pk, mode=PUBLIC, now=NOW, changes={"rule": {"favorite": True}})
    version = old_version(then, ENTRY_ENTITY, row.pk, mode=PRIVATE)
    assert version is not None
    assert _rule_row(version.rows).there == RULE_UNREADABLE
    assert (version.has_lost_links, version.lost_links) == (False, frozenset())

    there = record_of(ENTRY_ENTITY, row.pk)
    there["module"]["row"]["rule"] = newer
    shown = _rule_row(detail_of(hold(ENTRY_ENTITY, row.pk, there), mode=PUBLIC).rows)
    assert (shown.here, shown.there) == ("★", RULE_UNREADABLE)


@pytest.mark.django_db(transaction=True)
def test_a_received_tag_no_normal_entry_has_empties_the_list_without_the_pin(
    machines: TwoMachines,
) -> None:
    """Its name may be for an NSFW entry, so the text asks to open the NSFW section first: there
    the condition is as good as ever, and must not be thrown away."""
    make_fiction("Truyện A")
    row = make_filled({"kinds": [FICTION], "without_tags": [str(_new_tag("Buồn").pk)]})
    assert selectors.count_items(row, mode=PUBLIC) == 1  # where the tag was made
    machines.sync_both()

    received = selectors.get_collection(row.pk, mode=PUBLIC)
    assert selectors.list_items(row.pk, mode=PUBLIC) == []
    assert selectors.rule_problem(received, mode=PUBLIC) == (
        "Không thấy một tag của điều kiện nên bộ này đang trống. "
        "Mở NSFW để xem có lại không, hoặc sửa điều kiện."
    )
    assert [i.entry.name for i in selectors.list_items(row.pk, mode=PRIVATE)] == ["Truyện A"]
    assert selectors.rule_problem(received, mode=PRIVATE) is None


@pytest.mark.django_db(transaction=True)
def test_a_received_rule_with_a_deleted_tag_applies(machines: TwoMachines) -> None:
    """It never waits for the tag and is never refused; the list is empty, never wider."""
    make_fiction("Truyện A")
    tag = _new_tag("Buồn")
    row = make_filled({"kinds": [FICTION]})
    machines.sync_both()
    vault.delete_tag(tag.pk, mode=PRIVATE)
    machines.on("desktop")
    changed = services.update_collection(
        row.pk, mode=PUBLIC, now=NOW,
        changes={"rule": {"kinds": [FICTION], "without_tags": [str(tag.pk)]}},
    )  # fmt: skip
    machines.sync_both()

    assert machines.playing == "laptop"
    assert not Tag.objects.filter(pk=tag.pk).exists()
    assert not Conflict.objects.exists()
    received = selectors.get_collection(row.pk, mode=PRIVATE)
    assert received.rule == changed.rule
    assert selectors.list_items(row.pk, mode=PRIVATE) == []
    assert selectors.rule_problem(received, mode=PRIVATE) == selectors.RULE_TAG_NOT_SEEN


@pytest.mark.django_db
def test_an_old_rule_shows_in_words_and_is_taken_back() -> None:
    row = make_filled({"kinds": [FICTION]})
    old_rule = row.rule
    then = _backup()
    same = old_version(then, ENTRY_ENTITY, row.pk, mode=PRIVATE)
    assert same is not None
    assert (same.state, _rule_row(same.rows).differs) == (State.EQUAL, False)

    services.update_collection(row.pk, mode=PUBLIC, now=NOW, changes={"rule": {"favorite": True}})
    version = old_version(then, ENTRY_ENTITY, row.pk, mode=PRIVATE)
    assert version is not None
    assert version.rev is not None
    shown = _rule_row(version.rows)
    assert (version.state, shown.here, shown.there) == (State.CHANGED, "★", "Truyện")
    _take(then, version, row.pk)
    assert Collection.objects.get(pk=row.pk).rule == old_rule


@pytest.mark.django_db
@pytest.mark.parametrize("key", ["tags", "without_tags"])
def test_a_tag_of_an_old_rule_deleted_while_the_page_is_open_is_stale(key: str) -> None:
    tag = _new_tag("Buồn")
    row = make_filled({"kinds": [FICTION], key: [str(tag.pk)]})
    then = _backup()
    services.update_collection(row.pk, mode=PUBLIC, now=NOW, changes={"rule": {"favorite": True}})
    opened = old_version(then, ENTRY_ENTITY, row.pk, mode=PRIVATE)
    assert opened is not None
    assert (opened.has_lost_links, opened.lost_links) == (False, frozenset())

    vault.delete_tag(tag.pk, mode=PRIVATE)
    before = Collection.objects.get(pk=row.pk)
    with pytest.raises(sync.TakeBackStale):
        _take(then, opened, row.pk)
    after = Collection.objects.get(pk=row.pk)
    assert (after.rule, after.rev) == (before.rule, before.rev)

    # The page opened again says so, and then the owner may go ahead.
    again = old_version(then, ENTRY_ENTITY, row.pk, mode=PRIVATE)
    assert again is not None
    assert (again.has_lost_links, again.lost_links) == (True, frozenset({tag.pk}))
    _take(then, again, row.pk)
    assert _rule(Collection.objects.get(pk=row.pk))[key] == [str(tag.pk)]


@pytest.mark.django_db
def test_a_tag_of_an_old_rule_that_is_gone_keeps_its_name_from_the_backup() -> None:
    gone, kept = _new_tag("Buồn"), _new_tag("Vui")
    row = make_filled({"kinds": [FICTION], "tags": [str(kept.pk), str(gone.pk)]})
    then = _backup()
    vault.delete_tag(gone.pk, mode=PRIVATE)
    vault.rename_tag(kept.pk, mode=PRIVATE, name="Vui vẻ")
    services.update_collection(row.pk, mode=PUBLIC, now=NOW, changes={"rule": {"favorite": True}})
    version = old_version(then, ENTRY_ENTITY, row.pk, mode=PRIVATE)
    assert version is not None
    shown = _rule_row(version.rows)
    assert (shown.here, shown.there) == ("★", f"Truyện · Buồn (đã mất), {_name(kept)}")
    assert (version.has_lost_links, version.lost_links) == (True, frozenset({gone.pk}))
