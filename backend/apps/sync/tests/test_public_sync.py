"""Sync without the PIN (docs/modules/sync.md): the conflicts that touch no NSFW entry are
listed and settled, the others are only said to exist, and "Máy này" counts no record."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.test import Client

from apps.collection.models import Collection
from apps.collection.tests.factories import leftover_item, make_collection, make_filled
from apps.fiction.services import add_chapter
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.services import add_episodes, update_episode, update_film
from apps.film.tests.factories import make_film
from apps.finance.tests.factories import book, make_category, make_wallet
from apps.media import adapters as media_adapters
from apps.media.models import Media
from apps.media.services import add_media
from apps.media.tests.factories import configure_drive, drop_copies, picture_bytes, upload
from apps.people import services as people
from apps.people.models import Credit, PersonRole, RelationshipKind
from apps.people.tests.factories import make_account, make_person
from apps.sync import selectors, services
from apps.sync.comparison import ComparisonRow
from apps.sync.models import Conflict, ConflictClosed, ConflictKind, Machine
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, item, record_now, with_rev
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.text import normalize_name
from tests.helpers import assert_pin_page, make_owner_client, unlock

pytestmark = pytest.mark.django_db
PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
CREDIT = "people.credit"
LEDGER = "finance.ledgerentry"
ITEM = "collection.collectionitem"
MACHINE = "/admin/sync/machine/"
QUEUE = "/admin/sync/conflict/"
HIDDEN_NOTICE = "Có xung đột cần PIN để xem."


@pytest.fixture(autouse=True)
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


def _hold(
    entity: str,
    entity_id: UUID,
    record: dict[str, Any] | None,
    *,
    kind: ConflictKind = ConflictKind.BOTH_EDITED,
    closed: bool = False,
) -> Conflict:
    """A conflict as apply leaves it, for a record the laptop sent."""
    rev = new_id()
    sent = None if record is None else with_rev(record, rev)
    incoming = item(entity, entity_id, base=new_id(), rev=rev, record=sent,
                    operation="tombstone" if record is None else "upsert")  # fmt: skip
    return Conflict.objects.create(
        entity=entity, entity_id=entity_id, kind=kind, machine="laptop", sequence=1,
        incoming=json.dumps(incoming, default=str), detected_at=NOW,
        closed_at=NOW if closed else None,
        closed_how=ConflictClosed.TOOK_THERE if closed else "",
    )  # fmt: skip


def _record(entity: str, entity_id: UUID) -> dict[str, Any]:
    record = record_now(entity, entity_id)
    assert record is not None
    return record


def _edited(entry: Entry, **fields: Any) -> dict[str, Any]:
    record = _record(ENTRY_ENTITY, entry.pk)
    record["entry"].update(fields)
    return record


def _hidden_story() -> Entry:
    return make_fiction("Truyện CANARY-PRIVATE", nsfw=True)


# --- which conflicts are hidden: each rule, failing closed ------------------------------


def _nsfw_here() -> Conflict:
    story = _hidden_story()
    return _hold(ENTRY_ENTITY, story.pk, _edited(story, nsfw=False))


def _nsfw_there() -> Conflict:
    story = make_fiction("Truyện CANARY-PRIVATE")
    return _hold(ENTRY_ENTITY, story.pk, _edited(story, nsfw=True))


def _mark_not_readable_there() -> Conflict:
    story = make_fiction("Truyện CANARY-PRIVATE")
    return _hold(ENTRY_ENTITY, story.pk, _edited(story, nsfw=None))


def _nsfw_there_never_here() -> Conflict:
    story = _hidden_story()
    record = _record(ENTRY_ENTITY, story.pk)
    Entry.objects.filter(pk=story.pk).delete()
    return _hold(ENTRY_ENTITY, story.pk, record, kind=ConflictKind.NEVER_HERE)


def _nsfw_here_deleted_there() -> Conflict:
    return _hold(ENTRY_ENTITY, _hidden_story().pk, None, kind=ConflictKind.DELETED_THERE)


def _picture_of_an_nsfw_entry() -> Conflict:
    picture = Media.objects.create(
        entry=_hidden_story(), sha256="0" * 64, content_type="image/png", width=1,
        height=1, size=1, created_at=NOW,
    )  # fmt: skip
    return _hold("media.media", picture.pk, _record("media.media", picture.pk))


def _chapter_of_an_nsfw_story() -> Conflict:
    chapter = add_chapter(
        _hidden_story().pk, mode=PRIVATE, number=Decimal("1"), note="Ghi chú CANARY-PRIVATE"
    )
    record = _record("fiction.chapter", chapter.pk)
    record["row"]["note"] = "Ghi chú mới CANARY-PRIVATE"
    return _hold("fiction.chapter", chapter.pk, record)


def _episode_of_an_nsfw_film() -> Conflict:
    hidden_film = make_film("Phim CANARY-PRIVATE", nsfw=True)
    [episode] = add_episodes(hidden_film.pk, mode=PRIVATE, season=1, first=1, last=1)
    update_episode(episode.pk, mode=PRIVATE, changes={"note": "Ghi chú CANARY-PRIVATE"})
    record = _record("film.episode", episode.pk)
    record["row"]["note"] = "Ghi chú mới CANARY-PRIVATE"
    return _hold("film.episode", episode.pk, record)


def _arc_of_an_nsfw_work() -> Conflict:
    arc = vault.add_arc(
        _hidden_story().pk,
        mode=PRIVATE,
        name="Giai đoạn CANARY-PRIVATE",
        summary="Tóm tắt CANARY-PRIVATE",
    )
    record = _record("vault.workarc", arc.pk)
    record["row"]["summary"] = "Tóm tắt mới CANARY-PRIVATE"
    return _hold("vault.workarc", arc.pk, record)


def _link_to_an_nsfw_entry_here() -> Conflict:
    credit = people.add_credit(
        make_fiction().pk, mode=PRIVATE, person_id=make_person("CANARY-PRIVATE", nsfw=True).pk,
        role="author",
    )  # fmt: skip
    record = _record(CREDIT, credit.pk)
    record["row"]["person_id"] = make_person("Người thường").pk
    return _hold(CREDIT, credit.pk, record)


def _link_to_an_nsfw_entry_there() -> Conflict:
    credit = people.add_credit(
        make_fiction().pk, mode=PRIVATE, person_id=make_person().pk, role="author"
    )
    record = _record(CREDIT, credit.pk)
    record["row"]["person_id"] = make_person("CANARY-PRIVATE", nsfw=True).pk
    return _hold(CREDIT, credit.pk, record)


def _hidden_person_named_by_a_number() -> Conflict:
    """A UUID may come as a JSON number too: Django's field takes it as one."""
    credit = people.add_credit(
        make_fiction().pk, mode=PRIVATE, person_id=make_person("Người thường").pk, role="author"
    )
    record = _record(CREDIT, credit.pk)
    record["row"]["person_id"] = make_person("CANARY-PRIVATE", nsfw=True).pk.int
    return _hold(CREDIT, credit.pk, record)


def _source_story_is_nsfw_here() -> Conflict:
    film = make_film()
    record = _record(ENTRY_ENTITY, film.pk)
    update_film(film.pk, mode=PRIVATE, now=T0, changes={"adapted_from": _hidden_story().pk})
    return _hold(ENTRY_ENTITY, film.pk, record)


def _source_story_is_nsfw_there() -> Conflict:
    film = make_film()
    record = _record(ENTRY_ENTITY, film.pk)
    record["module"]["row"]["adapted_from_id"] = _hidden_story().pk
    return _hold(ENTRY_ENTITY, film.pk, record)


def _nsfw_item_of_a_normal_collection() -> Conflict:
    row = leftover_item(make_collection(), _hidden_story())
    return _hold(ITEM, row.pk, None, kind=ConflictKind.DELETED_THERE)


def _nsfw_collection() -> Conflict:  # an entry like any other
    shelf = make_collection("Bộ CANARY-PRIVATE", nsfw=True)
    return _hold(ENTRY_ENTITY, shelf.pk, _edited(shelf, favorite=True))


def _names_an_entry_unknown_here() -> Conflict:
    credit = people.add_credit(
        make_fiction().pk, mode=PRIVATE, person_id=make_person().pk, role="author"
    )
    record = _record(CREDIT, credit.pk)
    record["row"]["person_id"] = new_id()
    return _hold(CREDIT, credit.pk, record, kind=ConflictKind.MISSING_LINK)


def _delete_takes_a_link_to_an_nsfw_entry() -> Conflict:
    person = make_person("Người thường")
    people.add_credit(_hidden_story().pk, mode=PRIVATE, person_id=person.pk, role="author")
    return _hold(ENTRY_ENTITY, person.pk, None, kind=ConflictKind.DELETED_WITH_NEW)


def _tag_only_on_nsfw_entries() -> Conflict:
    group = vault.create_group(mode=PRIVATE, name="Nhóm thường")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="CANARY-PRIVATE")
    vault.tag_entry(_hidden_story().pk, tag.pk, mode=PRIVATE, now=T0)
    return _hold("vault.tag", tag.pk, _record("vault.tag", tag.pk))


def _tag_named_like_a_hidden_one() -> Conflict:
    """A clash: the laptop gave a tag of a normal entry the name of a tag hidden here."""
    held = _tag_only_on_nsfw_entries()
    hidden = Tag.objects.get(pk=held.entity_id)
    held.delete()
    tag = vault.create_tag(hidden.group_id, mode=PRIVATE, name="Tag thường")
    vault.tag_entry(make_fiction().pk, tag.pk, mode=PRIVATE, now=T0)
    record = _record("vault.tag", tag.pk)
    record["row"] |= {"name": hidden.name, "normalized": hidden.normalized}
    return _hold("vault.tag", tag.pk, record, kind=ConflictKind.CLASH)


def _group_named_like_a_hidden_one() -> Conflict:
    held = _tag_only_on_nsfw_entries()
    hidden = Tag.objects.get(pk=held.entity_id).group
    held.delete()
    group = vault.create_group(mode=PRIVATE, name="Nhóm của tag thường")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag thường")
    vault.tag_entry(make_fiction().pk, tag.pk, mode=PRIVATE, now=T0)
    record = _record("vault.taggroup", group.pk)
    record["row"] |= {"name": hidden.name, "normalized": hidden.normalized}
    return _hold("vault.taggroup", group.pk, record, kind=ConflictKind.CLASH)


def _account_with_the_id_of_a_hidden_one() -> Conflict:
    """A clash the owner could not fix: the record it is with does not show."""
    make_account("Kênh CANARY-PRIVATE", external_id="CANARY-PRIVATE-7", nsfw=True)
    theirs = make_account("Kênh thường", handle="kenh_thuong")
    record = _record(ENTRY_ENTITY, theirs.pk)
    Entry.objects.filter(pk=theirs.pk).delete()
    record["module"]["row"]["external_id"] = "canary-private-7"  # letter case does not count
    return _hold(ENTRY_ENTITY, theirs.pk, record, kind=ConflictKind.CLASH)


def _second_me_beside_a_hidden_one() -> Conflict:
    make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME, nsfw=True)
    theirs = make_person("Tôi")
    record = _record(ENTRY_ENTITY, theirs.pk)
    record["module"]["row"]["role"] = PersonRole.ME.value
    return _hold(ENTRY_ENTITY, theirs.pk, record, kind=ConflictKind.CLASH)


def _delete_empties_the_holder_of_an_nsfw_account() -> Conflict:
    person = make_person("Người thường")
    make_account("Kênh CANARY-PRIVATE", person=person, nsfw=True)
    return _hold(ENTRY_ENTITY, person.pk, None, kind=ConflictKind.DELETED_THERE)


def _delete_empties_the_source_of_an_nsfw_film() -> Conflict:
    story = make_fiction("Truyện thường")
    film = make_film("Phim CANARY-PRIVATE", nsfw=True)
    update_film(film.pk, mode=PRIVATE, now=T0, changes={"adapted_from": story.pk})
    return _hold(ENTRY_ENTITY, story.pk, None, kind=ConflictKind.DELETED_THERE)


def _names_a_tag_hidden_here() -> Conflict:
    """The laptop put a tag on a normal entry; here it sits only on NSFW ones."""
    held = _tag_only_on_nsfw_entries()
    held.delete()
    story = make_fiction("Truyện CANARY")
    record = _edited(story, rating=5)
    row = {"id": str(new_id()), "entry_id": str(story.pk), "tag_id": str(held.entity_id)}
    record["children"]["vault.entrytag"] = [row]
    return _hold(ENTRY_ENTITY, story.pk, record)


def _own_rule_names_a_tag_hidden_here() -> Conflict:
    """The conditions of a normal collection here name such a tag; the laptop's do not."""
    held = _tag_only_on_nsfw_entries()
    held.delete()
    row = make_filled({"favorite": True}, "Bộ CANARY")
    record = _record(ENTRY_ENTITY, row.pk)
    assert isinstance(row.rule, dict)
    named = {**row.rule, "without_tags": [str(held.entity_id)]}
    Collection.objects.filter(pk=row.pk).update(rule=named)
    return _hold(ENTRY_ENTITY, row.pk, record)


def _names_a_group_hidden_here() -> Conflict:
    held = _tag_only_on_nsfw_entries()
    record = held.incoming_item()["record"]
    held.delete()
    record["row"] |= {"id": new_id(), "name": "Tag thường", "normalized": "tag thuong"}
    return _hold("vault.tag", record["row"]["id"], record, kind=ConflictKind.NEVER_HERE)


def _key_not_readable_there() -> Conflict:
    held = _tag_only_on_nsfw_entries()
    record = held.incoming_item()["record"]
    held.delete()
    record["row"] |= {"id": new_id(), "group_id": "CANARY-PRIVATE"}
    return _hold("vault.tag", record["row"]["id"], record, kind=ConflictKind.CLASH)


def _new_tag(name: str, group_id: UUID) -> tuple[UUID, dict[str, Any]]:
    """A tag the laptop made, not here."""
    theirs = new_id()
    row = {"id": theirs, "group_id": group_id, "name": name, "normalized": normalize_name(name)}
    return theirs, {"model": "vault.tag", "row": row}


def _new_tag_whose_name_is_taken_here() -> Conflict:
    """The tag here shows, but nobody can tell what the laptop's one is for."""
    group = vault.create_group(mode=PUBLIC, name="Nhóm thường")
    vault.create_tag(group.pk, mode=PUBLIC, name="Tag thường")
    return _hold("vault.tag", *_new_tag("Tag thường", group.pk), kind=ConflictKind.CLASH)


def _new_tag_whose_group_is_not_here() -> Conflict:
    return _hold("vault.tag", *_new_tag("CANARY-PRIVATE", new_id()), kind=ConflictKind.MISSING_LINK)


def _group_deleted_here_and_renamed_there() -> Conflict:
    group = vault.create_group(mode=PUBLIC, name="Nhóm thường")
    record = _record("vault.taggroup", group.pk)
    vault.delete_group(group.pk, mode=PUBLIC)
    record["row"] |= {"name": "CANARY-PRIVATE", "normalized": normalize_name("CANARY-PRIVATE")}
    return _hold("vault.taggroup", group.pk, record, kind=ConflictKind.DELETED_HERE)


def _unused_tag_renamed_on_both() -> Conflict:
    """The tag here shows; the laptop's name for it may be for an NSFW entry that waits."""
    group = vault.create_group(mode=PUBLIC, name="Nhóm thường")
    tag = vault.create_tag(group.pk, mode=PUBLIC, name="Tag thường")
    record = _record("vault.tag", tag.pk)
    vault.rename_tag(tag.pk, mode=PUBLIC, name="Tag đổi ở đây")
    record["row"] |= {"name": "CANARY-PRIVATE", "normalized": normalize_name("CANARY-PRIVATE")}
    return _hold("vault.tag", tag.pk, record)


def _group_renamed_on_both(there: str) -> Conflict:
    group = vault.create_group(mode=PUBLIC, name="Nhóm thường")
    record = _record("vault.taggroup", group.pk)
    vault.update_group(
        group.pk, mode=PUBLIC, name="Nhóm đổi ở đây", single_choice=False, position=group.position
    )
    record["row"] |= {"name": there, "normalized": normalize_name(there)}
    return _hold("vault.taggroup", group.pk, record)


def _empty_group_renamed_on_both() -> Conflict:
    return _group_renamed_on_both("CANARY-PRIVATE")


def _nothing_left_on_either_machine() -> Conflict:
    return _hold(ENTRY_ENTITY, new_id(), None, closed=True)


def _kind_this_app_does_not_know() -> Conflict:
    return _hold("vault.unlisted", new_id(), {"model": "vault.unlisted", "row": {"rev": ""}})


HIDDEN: list[Callable[[], Conflict]] = [
    _nsfw_here, _nsfw_there, _mark_not_readable_there, _nsfw_there_never_here,
    _nsfw_here_deleted_there, _picture_of_an_nsfw_entry,
    _chapter_of_an_nsfw_story, _episode_of_an_nsfw_film, _arc_of_an_nsfw_work,
    _link_to_an_nsfw_entry_here,
    _link_to_an_nsfw_entry_there, _hidden_person_named_by_a_number,
    _source_story_is_nsfw_here, _source_story_is_nsfw_there,
    _nsfw_item_of_a_normal_collection, _nsfw_collection, _names_an_entry_unknown_here,
    _delete_takes_a_link_to_an_nsfw_entry, _tag_only_on_nsfw_entries,
    _tag_named_like_a_hidden_one, _group_named_like_a_hidden_one,
    _account_with_the_id_of_a_hidden_one, _second_me_beside_a_hidden_one,
    _delete_empties_the_holder_of_an_nsfw_account, _delete_empties_the_source_of_an_nsfw_film,
    _names_a_tag_hidden_here, _own_rule_names_a_tag_hidden_here,
    _names_a_group_hidden_here, _key_not_readable_there,
    _new_tag_whose_name_is_taken_here, _new_tag_whose_group_is_not_here,
    _group_deleted_here_and_renamed_there,
    _unused_tag_renamed_on_both, _empty_group_renamed_on_both,
    _nothing_left_on_either_machine, _kind_this_app_does_not_know,
]  # fmt: skip


@pytest.mark.parametrize("make", HIDDEN)
def test_a_conflict_that_touches_an_nsfw_entry_is_hidden_without_the_pin(
    make: Callable[[], Conflict],
) -> None:
    normal = make_fiction("Truyện thường")
    shown = _hold(ENTRY_ENTITY, normal.pk, _edited(normal, rating=5))
    hidden = make()
    is_open = hidden.closed_at is None
    assert set(selectors.list_conflicts(mode=PRIVATE)) == {shown, hidden}
    assert list(selectors.list_conflicts(mode=PUBLIC)) == [shown]
    assert selectors.has_hidden_conflict(mode=PUBLIC) is is_open
    assert selectors.has_hidden_conflict(mode=PRIVATE) is False
    assert selectors.get_conflict(hidden.pk, mode=PUBLIC) is None
    assert selectors.conflict_detail(hidden.pk, mode=PUBLIC) is None

    seen = services.Seen(here=None, there=UUID(hidden.incoming_item()["rev"]))
    for choose in (services.keep_here, services.take_there):
        with pytest.raises(services.ConflictNotFound):
            choose(hidden.pk, mode=PUBLIC, seen=seen, now=NOW)
    with pytest.raises(services.ConflictNotFound):
        services.resolve_by_field(hidden.pk, mode=PUBLIC, seen=seen, picks={}, now=NOW)

    client = make_owner_client()
    page = client.get(f"{QUEUE}{hidden.pk}/change/")
    unknown = client.get(f"{QUEUE}{uuid4()}/change/")
    assert page.status_code == unknown.status_code == 404
    form = {"here_rev": "", "there_rev": hidden.incoming_item()["rev"], "confirmed": "1"}
    form["pick-vault.entry.rating"] = "there"
    for choice in ("keep", "take", "fields"):
        assert client.post(f"{QUEUE}{hidden.pk}/{choice}/", form).status_code == 404
    before = hidden.closed_at
    hidden.refresh_from_db()
    assert hidden.closed_at == before

    queue, machine = (client.get(url).content.decode() for url in (QUEUE, MACHINE))
    assert str(shown.pk) in queue
    assert str(hidden.pk) not in queue
    for text in (queue, machine):
        assert (HIDDEN_NOTICE in text) is is_open
        assert "CANARY" not in text
    assert "xung đột đang chờ: 1<" in machine

    unlock(client)
    queue, machine = (client.get(url).content.decode() for url in (QUEUE, MACHINE))
    assert str(hidden.pk) in queue
    assert HIDDEN_NOTICE not in queue + machine
    assert f"xung đột đang chờ: {1 + is_open}<" in machine


def test_a_person_named_by_a_number_shows_with_the_pin() -> None:
    conflict = _hidden_person_named_by_a_number()
    client = make_owner_client()
    unlock(client)
    page = client.get(f"{QUEUE}{conflict.pk}/change/")
    assert page.status_code == 200
    assert "CANARY-PRIVATE" in page.content.decode()


# --- a tag that is not on this machine: shown without the PIN, but not by its id --------

NOT_HERE = "(chưa có ở máy này)"


def _row_in_both_modes(conflict: Conflict, field: str, *ids: UUID) -> list[ComparisonRow]:
    """The row of a field without the PIN and with it, once no page without it holds an id."""
    client = make_owner_client()
    page = client.get(f"{QUEUE}{conflict.pk}/change/")
    assert page.status_code == 200
    assert NOT_HERE in page.content.decode()
    assert not any(str(pk) in page.content.decode() for pk in ids)
    rows = []
    for mode in (PUBLIC, PRIVATE):
        detail = selectors.conflict_detail(conflict.pk, mode=mode)
        assert detail is not None
        rows += [row for row in detail.rows if row.field == field]
    return rows


@pytest.mark.parametrize("key", ["tags", "without_tags"])
@pytest.mark.parametrize("side", ["here", "there"])
def test_a_rule_names_a_tag_not_here_by_its_id_only_with_the_pin(key: str, side: str) -> None:
    row, tag = make_filled({"kinds": ["fiction.fiction"]}), new_id()
    record = _record(ENTRY_ENTITY, row.pk)
    assert isinstance(row.rule, dict)
    named = {**row.rule, key: [str(tag)]}
    if side == "here":
        Collection.objects.filter(pk=row.pk).update(rule=named)
    else:
        record["module"]["row"]["rule"] = named
    without, with_pin = _row_in_both_modes(
        _hold(ENTRY_ENTITY, row.pk, record), "Điều kiện", tag
    )  # fmt: skip
    before = "Truyện · " if key == "tags" else "Truyện · không có: "
    assert getattr(without, side) == f"{before}{NOT_HERE}"
    assert getattr(with_pin, side) == f"{before}{tag}"


def test_two_rules_with_different_tags_not_here_still_differ_without_the_pin() -> None:
    row, mine, theirs = make_filled({"kinds": ["fiction.fiction"]}), new_id(), new_id()
    record = _record(ENTRY_ENTITY, row.pk)
    assert isinstance(row.rule, dict)
    Collection.objects.filter(pk=row.pk).update(rule={**row.rule, "tags": [str(mine)]})
    record["module"]["row"]["rule"] = {**row.rule, "tags": [str(theirs)]}
    conflict = _hold(ENTRY_ENTITY, row.pk, record)
    without, _ = _row_in_both_modes(conflict, "Điều kiện", mine, theirs)
    assert without.here == without.there == f"Truyện · {NOT_HERE}"
    assert (without.differs, without.choice) == (True, "collection.collection.rule")


def test_an_entry_names_a_tag_not_here_by_its_id_only_with_the_pin() -> None:
    story, tag = make_fiction("Truyện thường"), new_id()
    record = _record(ENTRY_ENTITY, story.pk)
    link = {"id": str(new_id()), "entry_id": str(story.pk), "tag_id": str(tag)}
    record["children"]["vault.entrytag"] = [link]
    without, with_pin = _row_in_both_modes(
        _hold(ENTRY_ENTITY, story.pk, record), "Tag của mục", tag
    )  # fmt: skip
    assert (without.there, without.differs) == (f"Tag: {NOT_HERE}", True)
    assert with_pin.there == f"Tag: {tag}"


# --- normal conflicts are listed, opened and settled without the PIN --------------------


def _both_edited() -> Conflict:
    story = make_fiction("Truyện thường")
    return _hold(ENTRY_ENTITY, story.pk, _edited(story, rating=5))


def _never_here() -> Conflict:
    story = make_fiction("Truyện thường")
    record = _record(ENTRY_ENTITY, story.pk)
    Entry.objects.filter(pk=story.pk).delete()
    SyncChange.objects.filter(entity_id=story.pk).delete()
    return _hold(ENTRY_ENTITY, story.pk, record, kind=ConflictKind.NEVER_HERE)


def _deleted_with_normal_links() -> Conflict:
    person = make_person("Người thường")
    people.add_credit(
        make_fiction("Truyện thường").pk, mode=PRIVATE, person_id=person.pk, role="author"
    )
    make_account("Tài khoản thường", person=person)
    return _hold(ENTRY_ENTITY, person.pk, None, kind=ConflictKind.DELETED_WITH_NEW)


def _credit_between_normal_entries() -> Conflict:
    credit = people.add_credit(
        make_fiction().pk, mode=PRIVATE, person_id=make_person().pk, role="author"
    )
    return _hold(CREDIT, credit.pk, _record(CREDIT, credit.pk))


def _item_between_normal_entries() -> Conflict:
    shelf = make_collection()
    leftover_item(shelf, _hidden_story(), position=1)  # no mode shows it
    row = leftover_item(shelf, make_fiction(), position=2)  # the first item shown
    return _hold(ITEM, row.pk, _record(ITEM, row.pk))


def _tag_on_normal_and_nsfw_entries() -> Conflict:
    group = vault.create_group(mode=PRIVATE, name="Nhóm thường")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag thường")
    for story in (make_fiction(), _hidden_story()):
        vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    return _hold("vault.tag", tag.pk, _record("vault.tag", tag.pk))


def _normal_entry_in_the_trash() -> Conflict:
    story = make_fiction("Truyện thường")
    record = _edited(story, rating=5)
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    return _hold(ENTRY_ENTITY, story.pk, record)


def _tag_named_like_a_hidden_one_of_another_group() -> Conflict:
    """Two groups may each have an "HE": the names meet only inside one group."""
    for name in ("Nhóm một", "Nhóm hai"):
        group = vault.create_group(mode=PRIVATE, name=name)
        tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag cùng tên")
        story = _hidden_story() if name == "Nhóm một" else make_fiction()
        vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    return _hold("vault.tag", tag.pk, _record("vault.tag", tag.pk))


def _group_of_a_used_tag_renamed_on_both() -> Conflict:
    conflict = _group_renamed_on_both("Nhóm đổi ở máy kia")
    tag = vault.create_tag(conflict.entity_id, mode=PUBLIC, name="Tag thường")
    vault.tag_entry(make_fiction().pk, tag.pk, mode=PUBLIC, now=T0)
    return conflict


def _account_with_an_id_of_its_own() -> Conflict:
    make_account("Kênh CANARY-PRIVATE", external_id="7", nsfw=True)
    make_account("Kênh CANARY-PRIVATE không ID", nsfw=True)
    account = make_account("Kênh thường", handle="kenh_thuong")  # no id: equal to no other
    return _hold(ENTRY_ENTITY, account.pk, _edited(account, rating=5))


def _ledger_entry() -> Conflict:
    entry = book(make_wallet(), make_category(), "45000", occurred_on=date(2026, 12, 13))
    record = _record(LEDGER, entry.pk)
    record["row"]["amount"] = 46_000
    return _hold(LEDGER, entry.pk, record)


def _wallet() -> Conflict:
    wallet = make_wallet()
    record = _record(ENTRY_ENTITY, wallet.pk)
    record["module"]["row"]["opening_balance"] = 46_000
    return _hold(ENTRY_ENTITY, wallet.pk, record)


def _person_with_changed_relationship() -> Conflict:
    person = make_person(
        "Người thường", details=people.PersonDetails(relationships=[RelationshipKind.FRIEND])
    )
    record = _record(ENTRY_ENTITY, person.pk)
    record["children"]["people.personrelationship"][0]["kind"] = RelationshipKind.FAMILY.value
    return _hold(ENTRY_ENTITY, person.pk, record)


@pytest.mark.parametrize(
    ("make", "field", "there"),
    [
        (_ledger_entry, "Số tiền", "46000 VND"),
        (_wallet, "Số dư đầu", "46000 VND"),
        (_person_with_changed_relationship, "Quan hệ với tôi", "Quan hệ: Gia đình"),
    ],
)
def test_amounts_and_a_relationships_kind_show_without_the_pin(
    make: Callable[[], Conflict], field: str, there: str
) -> None:
    detail = selectors.conflict_detail(make().pk, mode=PUBLIC)
    assert detail is not None
    [row] = [row for row in detail.rows if row.differs]
    assert (row.field, row.there) == (field, there)


SHOWN: list[Callable[[], Conflict]] = [
    _ledger_entry, _wallet, _person_with_changed_relationship,
    _both_edited, _never_here, _deleted_with_normal_links, _credit_between_normal_entries,
    _item_between_normal_entries, _tag_on_normal_and_nsfw_entries, _normal_entry_in_the_trash,
    _tag_named_like_a_hidden_one_of_another_group, _group_of_a_used_tag_renamed_on_both,
    _account_with_an_id_of_its_own,
]  # fmt: skip


@pytest.mark.parametrize("make", SHOWN)
@pytest.mark.parametrize("choice", ["keep", "take"])
def test_a_normal_conflict_is_settled_without_the_pin(
    make: Callable[[], Conflict], choice: str
) -> None:
    conflict = make()
    assert list(selectors.list_conflicts(mode=PUBLIC)) == [conflict]
    assert selectors.has_hidden_conflict(mode=PUBLIC) is False
    public = selectors.conflict_detail(conflict.pk, mode=PUBLIC)
    with_pin = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert public is not None
    assert with_pin is not None
    left_out = [row for row in with_pin.rows if row not in public.rows]
    # The stored number of a credit or an item may differ from the rank shown elsewhere.
    assert [row.field for row in left_out] == ["Thứ tự"] * (conflict.entity in (CREDIT, ITEM))
    kept = [row for row in with_pin.rows if row not in left_out]
    assert public == replace(with_pin, rows=kept)

    client = make_owner_client()
    page = client.get(f"{QUEUE}{conflict.pk}/change/").content.decode()
    assert "Giữ bản máy này" in page
    assert "CANARY" not in page
    form = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page))
    form["confirmed"] = "1"
    done = client.post(f"{QUEUE}{conflict.pk}/{choice}/", form, follow=True)
    said = "Đã giữ bản máy này." if choice == "keep" else "Đã lấy bản máy kia."
    assert said in done.content.decode()
    conflict.refresh_from_db()
    assert conflict.closed_at is not None


@pytest.mark.parametrize("make", [_credit_between_normal_entries, _item_between_normal_entries])
def test_a_conflict_in_the_order_alone_says_so_without_a_number(
    make: Callable[[], Conflict],
) -> None:
    conflict = make()
    incoming = json.loads(conflict.incoming)
    here = incoming["record"]["row"]["position"]
    incoming["record"]["row"]["position"] = 4321
    conflict.incoming = json.dumps(incoming)
    conflict.save()

    public = selectors.conflict_detail(conflict.pk, mode=PUBLIC)
    with_pin = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert public is not None
    assert with_pin is not None
    choice = f"{conflict.entity}.position"
    assert [row for row in public.rows if row.differs] == [
        ComparisonRow("Thứ tự", "(khác nhau)", "(khác nhau)", differs=True, choice=choice)
    ]
    assert [row for row in with_pin.rows if row.differs] == [
        ComparisonRow("Thứ tự", str(here), "4321", differs=True, choice=choice)
    ]
    page = make_owner_client().get(f"{QUEUE}{conflict.pk}/change/").content.decode()
    assert page.count("(khác nhau)") == 2
    assert "4321" not in page


def test_taking_a_delete_without_the_pin_sends_the_whole_delete_list() -> None:
    conflict = _deleted_with_normal_links()
    detail = selectors.conflict_detail(conflict.pk, mode=PUBLIC)
    assert detail is not None
    assert detail.new_here_summary == "Người tham gia: 1"
    credit = Credit.objects.get()
    seen = services.Seen(
        here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest
    )
    services.take_there(conflict.pk, mode=PUBLIC, seen=seen, now=NOW)
    sent = SyncChange.objects.filter(entity_id=conflict.entity_id).latest("id")
    assert [row["id"] for row in sent.took or []] == [str(credit.pk)]


# --- "Máy này" --------------------------------------------------------------------------


def _body(client: Client) -> str:
    page = client.get(MACHINE).content.decode()
    return re.sub(r'(name="csrfmiddlewaretoken" value=)"\w+"', r"\1", page)  # new each time


def test_the_page_says_only_whether_changes_wait() -> None:
    client = make_owner_client()
    SyncChange.objects.all().delete()
    assert "Đã gửi hết." in _body(client)
    status = selectors.machine_status(mode=PUBLIC)
    assert (services.has_to_send(), status.waiting) == (False, None)
    one = make_fiction("Truyện thường")
    with_one = _body(client)
    assert "Có thay đổi chưa gửi." in with_one
    assert "thay đổi chờ gửi" not in with_one
    _hidden_story()
    assert _body(client) == with_one
    SyncChange.objects.filter(entity_id=one.pk).delete()  # only NSFW changes wait
    status = selectors.machine_status(mode=PUBLIC)
    assert (services.has_to_send(), status.waiting) == (True, None)
    waiting = SyncChange.objects.count()
    assert selectors.machine_status(mode=PRIVATE).waiting == waiting
    unlock(client)
    assert f"thay đổi chờ gửi: {waiting}" in _body(client)


def test_the_page_with_its_counts_is_not_sent_once_the_pin_ended(
    pin_ends: Callable[[Client], None],
) -> None:
    _nsfw_here()
    client = make_owner_client()
    unlock(client)
    page = _body(client)
    assert "xung đột đang chờ: 1<" in page
    assert f"thay đổi chờ gửi: {SyncChange.objects.count()}" in page
    pin_ends(client)
    assert_pin_page(client.get(MACHINE), back_to=MACHINE)


@pytest.fixture
def pictures(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    Machine.objects.all().delete()
    return configure_drive(settings, tmp_path / "pictures", monkeypatch)


def _add_picture(entry: Entry, color: str) -> None:
    add_media(entry.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color=color))], now=NOW)


ALL_HERE = "Ảnh: đã giữ đủ trên máy này."
SOME_MISSING = (
    "Ảnh: còn ảnh chưa có trên máy này. App tự tải dần khi đang mở; cần Google Drive đang "
    "chạy và có mạng."
)
DISK_FULL = (
    "Ảnh: còn ảnh chưa có trên máy này. Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải: dọn bớt "
    "ổ đĩa, app sẽ tự tải tiếp."
)


def test_the_picture_line_holds_no_number(pictures: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def notes() -> list[str]:
        return selectors.machine_status(mode=PUBLIC).notes

    assert notes() == [ALL_HERE]  # not "none": that would tell when only NSFW ones exist
    _add_picture(_hidden_story(), "red")
    assert notes() == [ALL_HERE]
    _add_picture(make_fiction("Truyện thường"), "blue")
    assert notes() == [ALL_HERE]
    drop_copies()
    assert notes() == [SOME_MISSING]
    monkeypatch.setattr(media_adapters, "free_bytes", lambda path: 1)
    assert notes() == [DISK_FULL]
    assert f"<p>{DISK_FULL}</p>" in _body(make_owner_client())
