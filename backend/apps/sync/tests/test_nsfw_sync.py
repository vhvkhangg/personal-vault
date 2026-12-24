"""An NSFW mark does not wait: once a bundle with a marked version is applied, the entry here has
the mark, even when that version waits as a conflict. Nothing else changes before a choice, and
a bundle that is not applied changes nothing (docs/modules/sync.md)."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.test import Client
from pytest_django.fixtures import Settings

from apps.assistant.models import Chunk
from apps.collection import selectors as collection_selectors
from apps.collection.models import CollectionItem
from apps.collection.services import add_item
from apps.collection.tests.factories import make_collection
from apps.fiction.selectors import list_fiction
from apps.fiction.tests.factories import make_fiction
from apps.media import selectors as media_selectors
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import private_picture, upload
from apps.people import selectors as people_selectors
from apps.people import services as people_services
from apps.people.models import CreditRole
from apps.people.tests.factories import make_person
from apps.sync import bundle, selectors, services
from apps.sync.models import Conflict, ConflictKind, ProblemKind, SyncProblem
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import (
    NOW,
    PRIVATE,
    SECRET,
    TwoMachines,
    deliver,
    item,
    record_now,
    with_rev,
)
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.admin_kit import STALE_FORM_MESSAGE
from apps.vault.models import ENTRY_ENTITY, TAG_ENTITY, Entry, SyncChange, Tag, TagGroup
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client, unlock

PUBLIC = PrivacyMode.PUBLIC
MEDIA_ENTITY = "media.media"

# `nsfw` of an entry; `is_primary` of an image.
STATES = {"public": False, "nsfw": True}
IMAGE_STATES = {"main": True, "plain": False}
_ORDERED_PAIRS = [(a, b) for a in STATES for b in STATES if a != b]
_IMAGE_PAIRS = [(a, b) for a in IMAGE_STATES for b in IMAGE_STATES if a != b]


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


@pytest.fixture
def machines(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> TwoMachines:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    keys.set(SECRET)
    return TwoMachines(data_dir)


def _set_state(entry_id: UUID, state: str) -> None:
    vault.set_nsfw(entry_id, mode=PRIVATE, nsfw=STATES[state], now=NOW)


def _state(entry_id: UUID) -> bool:
    return Entry.objects.get(pk=entry_id).nsfw


def _record(entity: str, entity_id: UUID) -> dict[str, Any]:
    record = record_now(entity, entity_id)
    assert record is not None
    return copy.deepcopy(record)


def _without_rev(record: dict[str, Any]) -> dict[str, Any]:
    return with_rev(copy.deepcopy(record), UUID(int=0))


def _open_conflict(entity_id: UUID) -> Conflict:
    return Conflict.objects.get(entity_id=entity_id, closed_at__isnull=True)


def _choose(entity_id: UUID, choice: str) -> None:
    conflict = _open_conflict(entity_id)
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    seen = services.Seen(
        here=detail.here_rev,
        there=detail.there_rev,
        new_here=detail.new_here_digest,
        nsfw=detail.here_nsfw,
    )
    choose = services.keep_here if choice == "keep" else services.take_there
    choose(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)


def _peer_file(
    drive: Path, sequence: int, *items: dict[str, Any], gives_up: int | None = None
) -> None:
    (drive / bundle.bundle_file_name("laptop", sequence)).write_bytes(
        bundle.make_bundle(
            items, machine="laptop", sequence=sequence, now=NOW, secret=SECRET, gives_up=gives_up
        )
    )


def _edit(entry_id: UUID, *, base: UUID | None, earlier: tuple[UUID, ...] = (),
          **fields: Any) -> dict[str, Any]:  # fmt: skip
    record = _record(ENTRY_ENTITY, entry_id)
    record["entry"].update(fields)
    rev = new_id()
    return item(ENTRY_ENTITY, entry_id, base=base, rev=rev, record=with_rev(record, rev),
                earlier=earlier)  # fmt: skip


def _marked(record: dict[str, Any]) -> dict[str, Any]:
    """The record as it is here once a mark arrived: the mark and nothing else, its rev too."""
    marked = copy.deepcopy(record)
    marked["entry"]["nsfw"] = True
    return marked


# --- both edited: only the mark arrives while it waits, then exactly the chosen version ----


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("choice", ["keep", "take"])
@pytest.mark.parametrize(("here", "there"), _ORDERED_PAIRS)
def test_both_edited_entry_ends_as_exactly_the_chosen_version(
    machines: TwoMachines, here: str, there: str, choice: str
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=STATES[here])
    machines.sync_both()

    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=NOW)
    _set_state(story.pk, there)
    theirs = _record(ENTRY_ENTITY, story.pk)
    services.sync_now(now=NOW)
    machines.on("desktop")
    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    ours = _marked(_record(ENTRY_ENTITY, story.pk))  # one of the two versions has the mark
    services.sync_now(now=NOW)

    assert _open_conflict(story.pk).kind == ConflictKind.BOTH_EDITED
    assert _record(ENTRY_ENTITY, story.pk) == ours

    _choose(story.pk, choice)
    chosen = _record(ENTRY_ENTITY, story.pk)
    assert _without_rev(chosen) == _without_rev(ours if choice == "keep" else theirs)
    assert _state(story.pk) == (choice == "keep" or STATES[there])

    machines.sync_both()
    assert _record(ENTRY_ENTITY, story.pk) == chosen
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    machines.sync_both()
    assert _record(ENTRY_ENTITY, story.pk) == chosen
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def _set_image(media_id: UUID, state: str) -> None:
    """Reach `state` through at least one real change, so the image always has a new rev."""
    primary = IMAGE_STATES[state]
    media_services.set_primary(media_id, mode=PRIVATE, primary=not primary)
    media_services.set_primary(media_id, mode=PRIVATE, primary=primary)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("choice", ["keep", "take"])
@pytest.mark.parametrize(("here", "there"), _IMAGE_PAIRS)
def test_both_edited_image_keeps_the_mark_of_the_chosen_version(
    machines: TwoMachines, here: str, there: str, choice: str
) -> None:
    story = make_fiction("Truyện có ảnh CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    machines.sync_both()

    _set_image(photo.pk, there)
    services.sync_now(now=NOW)
    machines.on("desktop")
    _set_image(photo.pk, here)
    ours = _record(MEDIA_ENTITY, photo.pk)
    services.sync_now(now=NOW)

    assert _open_conflict(photo.pk).kind == ConflictKind.BOTH_EDITED
    assert _record(MEDIA_ENTITY, photo.pk) == ours

    _choose(photo.pk, choice)
    chosen = _record(MEDIA_ENTITY, photo.pk)
    assert chosen["row"]["is_primary"] == IMAGE_STATES[here if choice == "keep" else there]

    machines.sync_both()
    assert _record(MEDIA_ENTITY, photo.pk) == chosen
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


# --- deleted on one side ------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("state", list(STATES))
def test_a_record_deleted_there_stays_as_it_is_and_comes_back_as_kept(
    machines: TwoMachines, state: str
) -> None:
    story = make_fiction("Truyện xóa bên kia CANARY-PRIVATE", nsfw=STATES[state])
    [main, plain] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=private_picture(color="blue"))],
    )
    machines.sync_both()

    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    services.sync_now(now=NOW)
    machines.on("desktop")
    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    ours = _record(ENTRY_ENTITY, story.pk)
    images = {photo.pk: _record(MEDIA_ENTITY, photo.pk) for photo in (main, plain)}
    services.sync_now(now=NOW)

    assert _open_conflict(story.pk).kind == ConflictKind.DELETED_THERE
    assert _record(ENTRY_ENTITY, story.pk) == ours
    assert {pk: _record(MEDIA_ENTITY, pk) for pk in images} == images
    if state == "public":
        assert list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()
        shown = {row.pk for row in media_selectors.list_media(story.pk, mode=PUBLIC)}
        assert shown == set(images)

    _choose(story.pk, "keep")
    chosen = _record(ENTRY_ENTITY, story.pk)
    assert _without_rev(chosen) == _without_rev(ours)
    machines.sync_both()

    assert _record(ENTRY_ENTITY, story.pk) == chosen
    for photo_id, image in images.items():
        assert _without_rev(_record(MEDIA_ENTITY, photo_id)) == _without_rev(image)
    assert Media.objects.get(is_primary=True).pk == main.pk
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("state", list(STATES))
def test_a_record_deleted_here_comes_back_as_exactly_their_version(
    machines: TwoMachines, state: str
) -> None:
    story = make_fiction("Truyện xóa ở đây CANARY-PRIVATE", nsfw=STATES[state])
    machines.sync_both()

    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=NOW)
    theirs = _record(ENTRY_ENTITY, story.pk)
    services.sync_now(now=NOW)
    machines.on("desktop")
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    services.sync_now(now=NOW)
    assert _open_conflict(story.pk).kind == ConflictKind.DELETED_HERE

    _choose(story.pk, "take")
    chosen = _record(ENTRY_ENTITY, story.pk)
    assert _without_rev(chosen) == _without_rev(theirs)
    machines.sync_both()
    assert _record(ENTRY_ENTITY, story.pk) == chosen
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


# --- a bundle that waits changes nothing here ---------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("edited_here", [False, True])
@pytest.mark.parametrize("waits", ["refused", "gap", "identity"])
def test_a_waiting_bundle_changes_nothing_here(
    desktop: Path, waits: str, edited_here: bool
) -> None:
    story = make_fiction("Truyện chờ gói CANARY-PRIVATE")
    marked = _edit(story.pk, base=story.rev, nsfw=True)
    deliver(desktop, [])
    identity = desktop / "laptop.machine.age"
    sealed = identity.read_bytes()
    if waits == "refused":
        _peer_file(desktop, 2, marked, {})
    elif waits == "gap":
        _peer_file(desktop, 3, marked)
    else:
        identity.write_bytes(b"damaged identity file")
        _peer_file(desktop, 2, marked)
    before = _record(ENTRY_ENTITY, story.pk)
    changes = SyncChange.objects.count()

    services.pull(now=NOW)
    services.apply_received(now=NOW)

    assert (
        SyncProblem.objects.get(machine="laptop").kind
        == {
            "refused": ProblemKind.CANNOT_APPLY,
            "gap": ProblemKind.GAP,
            "identity": ProblemKind.OTHER_PASSPHRASE,
        }[waits]
    )
    assert _record(ENTRY_ENTITY, story.pk) == before
    assert SyncChange.objects.count() == changes

    if edited_here:  # accepted: nothing waits for the other machine's mark
        vault.set_rating(story.pk, mode=PUBLIC, rating=4, now=NOW)
    assert list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()
    here = _record(ENTRY_ENTITY, story.pk)

    if waits == "gap":
        _peer_file(desktop, 2)
    else:
        identity.write_bytes(sealed)
        _peer_file(desktop, 2, marked)
    services.pull(now=NOW)
    services.apply_received(now=NOW)

    if edited_here:
        assert _open_conflict(story.pk).kind == ConflictKind.BOTH_EDITED
        assert _record(ENTRY_ENTITY, story.pk) == _marked(here)
    else:
        assert not Conflict.objects.exists()
        assert Entry.objects.get(pk=story.pk).rev == marked["rev"]
        assert _state(story.pk) == STATES["nsfw"]
        assert SyncChange.objects.count() == changes


@pytest.mark.django_db
def test_a_marked_version_our_later_edit_continues_is_skipped(desktop: Path) -> None:
    story = make_fiction("Truyện bỏ dấu NSFW CANARY-PRIVATE")
    marked = _edit(story.pk, base=story.rev, nsfw=True)
    deliver(desktop, [marked])
    assert services.apply_received(now=NOW) == 1
    _set_state(story.pk, "public")
    ours = _record(ENTRY_ENTITY, story.pk)

    deliver(desktop, [{**marked, "base_rev": None, "earlier_revs": [story.rev]}])
    assert services.apply_received(now=NOW) == 1

    assert not Conflict.objects.exists()
    assert _record(ENTRY_ENTITY, story.pk) == ours
    sequence = services.push(now=NOW)
    assert sequence is not None
    sent = bundle.read_bundle(
        (desktop / bundle.bundle_file_name("desktop", sequence)).read_bytes(), secret=SECRET
    )
    [change] = sent.changes
    assert change["rev"] == str(ours["entry"]["rev"])
    assert change["record"]["entry"]["nsfw"] is False


# --- a marked version that cannot apply marks the entry here at once -------------------------


@dataclass(frozen=True)
class _Example:
    """A story of both machines that the desktop marked NSFW, with what it added to it, and
    that the laptop edited before it synced."""

    story: UUID
    person: UUID
    picture: UUID
    credit: UUID
    tag: UUID
    group: UUID


@pytest.fixture
def example(machines: TwoMachines) -> _Example:
    """Left on the laptop, whose edit has not been sent and which has seen nothing yet."""
    story = make_fiction("Truyện CANARY-PRIVATE")
    person = make_person("Tác giả thường")
    machines.sync_both()
    machines.on("desktop")
    _set_state(story.pk, "nsfw")
    [picture] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    credit = people_services.add_credit(
        story.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.AUTHOR
    )
    group = vault.create_group(mode=PRIVATE, name="Nhóm CANARY-PRIVATE")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Mèo CANARY-PRIVATE")
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    services.sync_now(now=NOW)
    machines.on("laptop")
    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    return _Example(story.pk, person.pk, picture.pk, credit.pk, tag.pk, group.pk)


def _tag_ids(mode: PrivacyMode) -> set[UUID]:
    return {tag.id for group in vault_selectors.list_tag_groups(mode=mode) for tag in group.tags}


def _seen_in(mode: PrivacyMode, example: _Example) -> dict[str, bool]:
    """Which pieces of the example the mode shows on the machine being played."""
    found = vault_selectors.search_global("Truyện CANARY-PRIVATE", mode=mode, tag_ids=())
    groups = vault_selectors.list_tag_groups(mode=mode)
    works = people_selectors.list_person_works(example.person, mode=mode)
    return {
        "story": list_fiction(mode=mode).filter(pk=example.story).exists(),
        "search": example.story in {entry.pk for g in found.groups for entry in g.items},
        "picture": media_selectors.media_rows(mode=mode).filter(pk=example.picture).exists(),
        "credit": example.credit in {work.id for work in works},
        "tag": example.tag in _tag_ids(mode),
        "group": example.group in {group.id for group in groups},
        "conflict": selectors.list_conflicts(mode=mode).exists(),
    }


@pytest.mark.django_db(transaction=True)
def test_what_waits_with_a_marked_version_shows_nowhere_without_the_pin(
    example: _Example,
) -> None:
    ours = _record(ENTRY_ENTITY, example.story)
    chunks = Chunk.objects.filter(page_id=example.story)
    assert chunks.exists()
    changes = SyncChange.objects.count()

    services.sync_now(now=NOW)

    assert _open_conflict(example.story).kind == ConflictKind.BOTH_EDITED
    assert set(_seen_in(PUBLIC, example).values()) == {False}
    assert not chunks.exists()
    assert selectors.has_hidden_conflict(mode=PUBLIC)
    assert set(_seen_in(PRIVATE, example).values()) == {True}
    assert _record(ENTRY_ENTITY, example.story) == _marked(ours)  # the laptop's own edit stays
    assert SyncChange.objects.count() == changes


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("choice", ["keep", "take"])
@pytest.mark.parametrize("chosen_on", ["laptop", "desktop"])
def test_either_choice_on_either_machine_ends_equal_on_both(
    machines: TwoMachines, example: _Example, chosen_on: str, choice: str
) -> None:
    if chosen_on == "laptop":
        machines.on("desktop")
        theirs = _record(ENTRY_ENTITY, example.story)
        machines.on("laptop")
    else:
        theirs = _record(ENTRY_ENTITY, example.story)
        services.push(now=NOW)  # the laptop sends its edit and has received nothing
        machines.on("desktop")
    services.sync_now(now=NOW)
    here = _record(ENTRY_ENTITY, example.story)
    assert here["entry"]["nsfw"]

    _choose(example.story, choice)

    chosen = _record(ENTRY_ENTITY, example.story)
    assert _without_rev(chosen) == _without_rev(here if choice == "keep" else theirs)
    machines.sync_both()
    for _ in ("the other machine", "and back"):
        assert _record(ENTRY_ENTITY, example.story) == chosen
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
        machines.sync_both()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("saw_the_mark_first", [True, False])
def test_nothing_shows_once_the_other_machine_purged_the_marked_story(
    machines: TwoMachines, example: _Example, saw_the_mark_first: bool
) -> None:
    if saw_the_mark_first:
        services.sync_now(now=NOW)
    machines.on("desktop")
    vault.trash_entry(example.story, mode=PRIVATE, now=NOW)
    vault.purge_entry(example.story, mode=PRIVATE)
    services.sync_now(now=NOW)
    machines.on("laptop")

    services.sync_now(now=NOW)

    assert _open_conflict(example.story).kind in (
        ConflictKind.DELETED_THERE,
        ConflictKind.DELETED_WITH_NEW,
    )
    assert set(_seen_in(PUBLIC, example).values()) == {False}
    with_pin = _seen_in(PRIVATE, example)
    assert with_pin["story"]
    assert with_pin["tag"]


def _hold_own_version(drive: Path, story: Entry, *, own: dict[str, Any] | None = None) -> Conflict:
    """As after a restore: an own version whose prerequisite is gone holds the slot."""
    services.sync_now(now=NOW)
    own = own or _edit(story.pk, base=new_id(), rating=2)
    (drive / bundle.bundle_file_name("desktop", 2)).write_bytes(
        bundle.make_bundle([own], machine="desktop", sequence=2, now=NOW, secret=SECRET)
    )
    services.sync_now(now=NOW)
    held = _open_conflict(story.pk)
    assert (held.machine, held.incoming_item()["rev"]) == ("desktop", str(own["rev"]))
    return held


@pytest.mark.django_db
def test_a_marked_version_marks_here_while_an_own_conflict_keeps_the_slot(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    held = _hold_own_version(desktop, story)
    before = _record(ENTRY_ENTITY, story.pk)

    deliver(desktop, [_edit(story.pk, base=new_id(), nsfw=True)])
    assert services.apply_received(now=NOW) == 1

    own = held.incoming_item()
    waiting = _open_conflict(story.pk)  # the slot is the own one's still, now with the mark
    assert (waiting.pk, waiting.machine) == (held.pk, "desktop")
    assert waiting.incoming_item() == {**own, "record": _marked(own["record"])}
    assert _record(ENTRY_ENTITY, story.pk) == _marked(before)
    assert not list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()

    _choose(story.pk, "take")
    here = Entry.objects.get(pk=story.pk)
    assert (here.rating, here.nsfw) == (2, True)


@pytest.mark.django_db
def test_the_same_own_version_again_keeps_the_mark_that_came(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    own = _edit(story.pk, base=new_id(), rating=2)
    _hold_own_version(desktop, story, own=own)
    deliver(desktop, [_edit(story.pk, base=new_id(), nsfw=True)])
    services.apply_received(now=NOW)

    (desktop / bundle.bundle_file_name("desktop", 3)).write_bytes(
        bundle.make_bundle([own], machine="desktop", sequence=3, now=NOW, secret=SECRET)
    )
    assert services.sync_now(now=NOW).applied == 1

    waiting = _open_conflict(story.pk)
    assert (waiting.machine, waiting.sequence) == ("desktop", 3)
    assert waiting.incoming_item()["record"]["entry"]["nsfw"] is True


@pytest.mark.django_db
@pytest.mark.parametrize("named_as", ["base", "earlier"])
def test_an_own_version_that_took_that_very_mark_off_waits_without_it(
    desktop: Path, named_as: str
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    marked = _edit(story.pk, base=new_id(), nsfw=True)
    if named_as == "base":
        own = _edit(story.pk, base=marked["rev"], rating=2)
    else:
        own = _edit(story.pk, base=new_id(), earlier=(marked["rev"],), rating=2)
    held = _hold_own_version(desktop, story, own=own)

    deliver(desktop, [marked])
    assert services.apply_received(now=NOW) == 1

    assert _open_conflict(story.pk).incoming == held.incoming
    assert _state(story.pk)  # what is here is older than both, so the mark does not wait


@pytest.mark.django_db
def test_the_very_version_here_arriving_with_the_mark_marks_it(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    before = _record(ENTRY_ENTITY, story.pk)

    deliver(desktop, [
        item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=_marked(before))
    ])  # fmt: skip
    assert services.apply_received(now=NOW) == 1

    assert not Conflict.objects.exists()
    assert _record(ENTRY_ENTITY, story.pk) == _marked(before)


@pytest.mark.django_db
def test_an_earlier_unmarked_version_that_applies_leaves_the_mark(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    earlier = _edit(story.pk, base=story.rev, rating=4)
    marked = _with_tag(_edit(story.pk, base=earlier["rev"], nsfw=True), new_id())
    deliver(desktop, [marked])
    services.apply_received(now=NOW)
    assert _state(story.pk)

    deliver(desktop, [earlier])
    assert services.apply_received(now=NOW) == 1

    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.rating, here.nsfw) == (earlier["rev"], 4, True)
    assert _open_conflict(story.pk).kind == ConflictKind.MISSING_LINK


@pytest.mark.django_db
def test_a_mark_taken_off_here_stays_off_until_that_entry_is_news_again(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    other = make_fiction("Truyện khác")
    marked = _edit(story.pk, base=story.rev, nsfw=True)
    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    deliver(desktop, [marked])
    services.apply_received(now=NOW)
    assert _state(story.pk)

    _set_state(story.pk, "public")
    services.sync_now(now=NOW)
    deliver(desktop, [_edit(other.pk, base=other.rev, rating=1)])
    assert services.apply_received(now=NOW) == 1

    assert _open_conflict(story.pk).kind == ConflictKind.BOTH_EDITED
    assert not _state(story.pk)

    deliver(desktop, [_edit(story.pk, base=marked["rev"], nsfw=True, favorite=True)])
    services.apply_received(now=NOW)
    assert _state(story.pk)


def _with_tag(change: dict[str, Any], tag_id: UUID) -> dict[str, Any]:
    """The change with a tag on its entry; while the tag is not here, it waits for it."""
    row = {"id": new_id(), "entry_id": change["id"], "tag_id": tag_id}
    change["record"]["children"]["vault.entrytag"] = [row]
    return change


def _tag_of_the_laptop() -> dict[str, Any]:
    """The change that brings a tag of a built-in group, not here yet."""
    group = TagGroup.objects.get(name="Khác")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag chờ CANARY-PRIVATE")
    change = item(TAG_ENTITY, tag.pk, base=None, rev=tag.rev, record=_record(TAG_ENTITY, tag.pk))
    Tag.objects.filter(pk=tag.pk).delete()
    SyncChange.objects.filter(entity_id=tag.pk).delete()
    return change


@pytest.mark.django_db
def test_a_mark_taken_off_here_stays_off_when_the_marked_version_is_retried(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    deliver(desktop, [_with_tag(_edit(story.pk, base=story.rev, nsfw=True), new_id())])
    services.apply_received(now=NOW)
    assert _open_conflict(story.pk).kind == ConflictKind.MISSING_LINK  # a kind that is retried
    assert _state(story.pk)

    _set_state(story.pk, "public")
    services.sync_now(now=NOW)

    assert _open_conflict(story.pk).incoming_item()["record"]["entry"]["nsfw"] is True
    assert not _state(story.pk)


@pytest.mark.django_db
def test_a_mark_taken_off_here_stays_off_when_an_unmarked_version_cannot_apply(
    desktop: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    held = _hold_own_version(desktop, story, own=_edit(story.pk, base=new_id(), nsfw=True))
    assert _state(story.pk)
    _set_state(story.pk, "public")

    deliver(desktop, [_edit(story.pk, base=new_id(), rating=1)])
    assert services.apply_received(now=NOW) == 1

    assert _open_conflict(story.pk).incoming == held.incoming  # the marked one waits still
    assert not _state(story.pk)


@pytest.mark.django_db
def test_an_own_version_that_waited_for_a_link_leaves_the_mark_that_came_meanwhile(
    desktop: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    tag = _tag_of_the_laptop()
    own = _with_tag(_edit(story.pk, base=story.rev, rating=2), tag["id"])
    held = _hold_own_version(desktop, story, own=own)
    assert held.kind == ConflictKind.MISSING_LINK
    deliver(desktop, [_edit(story.pk, base=new_id(), nsfw=True)])
    services.apply_received(now=NOW)
    assert _state(story.pk)

    deliver(desktop, [tag])
    services.apply_received(now=NOW)

    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.rating, here.nsfw) == (own["rev"], 2, True)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_a_version_of_the_other_machine_that_waited_takes_the_mark_off(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    tag = _tag_of_the_laptop()
    theirs = _with_tag(_edit(story.pk, base=story.rev, nsfw=False), tag["id"])
    deliver(desktop, [theirs])
    services.apply_received(now=NOW)
    assert _open_conflict(story.pk).kind == ConflictKind.MISSING_LINK
    assert _state(story.pk)

    deliver(desktop, [tag])
    services.apply_received(now=NOW)

    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.nsfw) == (theirs["rev"], False)


# --- pages opened before the mark came -------------------------------------------------------


def _hidden_inputs(client: Client, url: str) -> dict[str, str]:
    """What the forms of a conflict page send back."""
    page = client.get(url).content.decode()
    return dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page))


@pytest.mark.django_db
def test_pages_opened_before_the_mark_came_write_nothing(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    held = _hold_own_version(desktop, story)
    client = make_owner_client()
    unlock(client)
    story_page = f"/admin/fiction/fiction/{story.pk}/change/"
    token = change_token(client, story_page)
    queue = f"/admin/sync/conflict/{held.pk}/"
    form = _hidden_inputs(client, f"{queue}change/")
    deliver(desktop, [_edit(story.pk, base=new_id(), nsfw=True)])
    services.apply_received(now=NOW)
    here, changes = _record(ENTRY_ENTITY, story.pk), SyncChange.objects.count()
    assert here["entry"]["nsfw"]

    typed = {**token, "name": "Truyện CANARY-PRIVATE", "format": story.format, "review": "Gõ ở đây"}
    saved = client.post(story_page, typed)
    assert STALE_FORM_MESSAGE in saved.content.decode()
    assert "Gõ ở đây" in saved.content.decode()
    for choice in ("keep", "take"):
        answer = client.post(f"{queue}{choice}/", form, follow=True)
        assert services.ConflictStale.public_message in answer.content.decode()

    assert _record(ENTRY_ENTITY, story.pk) == here
    assert SyncChange.objects.count() == changes
    assert _open_conflict(story.pk) == held

    again = _hidden_inputs(client, f"{queue}change/")  # opened now, the page shows the mark
    done = client.post(f"{queue}keep/", again, follow=True)
    assert "Đã giữ bản máy này." in done.content.decode()
    assert _without_rev(_record(ENTRY_ENTITY, story.pk)) == _without_rev(here)


@pytest.mark.django_db
def test_the_page_that_asks_before_a_delete_keeps_the_mark_it_was_shown(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    gone = item(ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=NOW)
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    client = make_owner_client()
    unlock(client)
    queue = f"/admin/sync/conflict/{_open_conflict(story.pk).pk}/"

    asked = client.post(f"{queue}take/", _hidden_inputs(client, f"{queue}change/"))
    form = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">',
                           asked.content.decode()))  # fmt: skip
    assert form["confirmed"] == "1"
    done = client.post(f"{queue}take/", form, follow=True)

    assert "Đã lấy bản máy kia." in done.content.decode()
    assert not Entry.objects.filter(pk=story.pk).exists()


# --- a tag nobody uses shows only where it was made -------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_an_unused_tag_of_the_other_machine_shows_once_a_normal_entry_has_it(
    machines: TwoMachines,
) -> None:
    group = vault.create_group(mode=PUBLIC, name="Nhóm mới")
    tag = vault.create_tag(group.pk, mode=PUBLIC, name="Mèo CANARY-PRIVATE")
    assert tag.pk in _tag_ids(PUBLIC)
    machines.sync_both()

    def shown(mode: PrivacyMode) -> tuple[bool, bool]:
        groups = {row.pk for row in vault_selectors.group_rows(mode=mode)}
        return tag.pk in _tag_ids(mode), group.pk in groups

    assert shown(PUBLIC) == (False, False)
    assert shown(PRIVATE) == (True, True)
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Mèo Mun CANARY-PRIVATE")
    assert shown(PUBLIC) == (False, False)
    vault.tag_entry(make_fiction("Truyện thường").pk, tag.pk, mode=PRIVATE, now=NOW)
    assert shown(PUBLIC) == (True, True)

    machines.sync_both()  # the desktop made it: there it never went
    assert Tag.objects.get(pk=tag.pk).name == "Mèo Mun CANARY-PRIVATE"
    assert shown(PUBLIC) == (True, True)


@pytest.mark.django_db(transaction=True)
def test_a_name_given_on_the_other_machine_to_what_was_made_here_needs_the_pin(
    machines: TwoMachines,
) -> None:
    group = vault.create_group(mode=PUBLIC, name="Nhóm trống")
    tag = vault.create_tag(
        vault.create_group(mode=PUBLIC, name="Nhóm có tag").pk, mode=PUBLIC, name="Tag mới"
    )
    machines.sync_both()
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Mèo CANARY-PRIVATE")
    vault.update_group(
        group.pk, mode=PRIVATE, name="Nhóm CANARY-PRIVATE", single_choice=False, position=9
    )
    machines.sync_both()  # back on the machine that made them

    assert Tag.objects.get(pk=tag.pk).name == "Mèo CANARY-PRIVATE"
    for mode, shows in ((PUBLIC, False), (PRIVATE, True)):
        assert (tag.pk in _tag_ids(mode)) is shows
        assert vault_selectors.group_rows(mode=mode).filter(pk=group.pk).exists() is shows


# --- a given-up bundle ----------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("edited_here", [False, True])
def test_a_mark_in_a_given_up_bundle_arrives_with_the_resend(
    desktop: Path, edited_here: bool
) -> None:
    story = make_fiction("Truyện gửi lại CANARY-PRIVATE")
    marked = _edit(story.pk, base=story.rev, nsfw=True)
    deliver(desktop, [], [marked, {}])
    assert services.apply_received(now=NOW) == 1
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY
    assert _state(story.pk) == STATES["public"]
    if edited_here:
        vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    ours = _record(ENTRY_ENTITY, story.pk)
    changes = SyncChange.objects.count()
    services.ask_resend(machine="laptop", sequence=2, now=NOW)

    _peer_file(desktop, 3, {**marked, "base_rev": None, "earlier_revs": [story.rev]}, gives_up=2)
    assert services.pull(now=NOW) == 1
    assert _record(ENTRY_ENTITY, story.pk) == ours
    assert services.apply_received(now=NOW) == 1

    assert SyncChange.objects.count() == changes
    if edited_here:
        assert _open_conflict(story.pk).incoming_item()["rev"] == str(marked["rev"])
        assert _record(ENTRY_ENTITY, story.pk) == _marked(ours)
    else:
        assert not Conflict.objects.exists()
        assert Entry.objects.get(pk=story.pk).rev == marked["rev"]
        assert _state(story.pk) == STATES["nsfw"]


# --- collections: a mark that arrives writes nothing here -----------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("marked_on", ["desktop", "laptop"])
def test_a_mixed_item_left_by_two_machines_shows_on_neither(
    machines: TwoMachines, marked_on: str
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    both, other = make_collection("Bộ có sẵn"), make_collection("Bộ thêm sau")
    known = add_item(both.pk, mode=PRIVATE, entry_id=story.pk)
    machines.sync_both()  # now on the laptop

    def mark() -> None:
        _set_state(story.pk, "nsfw")
        assert not CollectionItem.objects.filter(pk=known.pk).exists()

    def add() -> None:
        add_item(other.pk, mode=PUBLIC, entry_id=story.pk)

    here, there = (mark, add) if marked_on == "laptop" else (add, mark)
    here()
    services.sync_now(now=NOW)
    machines.on("desktop")
    there()
    machines.sync_both()
    machines.sync_both()

    for _ in ("one machine", "the other"):
        assert _state(story.pk) == STATES["nsfw"]
        assert not Conflict.objects.exists()
        [mixed] = CollectionItem.objects.all()  # the delete came, the new row stays stored
        assert mixed.collection_id == other.pk
        for mode in (PUBLIC, PRIVATE):
            assert list(collection_selectors.item_rows(mode=mode)) == []
            shelves = collection_selectors.list_collections(mode=mode)
            assert {row.pk: row.item_count for row in shelves} == {both.pk: 0, other.pk: 0}
        assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
        machines.on("laptop" if machines.playing == "desktop" else "desktop")


# --- restore --------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_a_mark_taken_off_on_purpose_stays_off_on_both_after_a_restore(
    machines: TwoMachines,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    name = services.backup_now(now=NOW)
    machines.sync_both()  # now on the laptop
    _set_state(story.pk, "nsfw")
    machines.sync_both()  # now on the desktop
    assert _state(story.pk)
    _set_state(story.pk, "public")
    unmarked = _record(ENTRY_ENTITY, story.pk)
    machines.sync_both()
    assert _record(ENTRY_ENTITY, story.pk) == unmarked
    machines.on("desktop")

    machines.restore_desktop(name)
    services.sync_now(now=NOW)

    for _ in ("the desktop", "the laptop", "and back"):
        assert _record(ENTRY_ENTITY, story.pk) == unmarked
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        machines.sync_both()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("peer_had_it", [True, False])
def test_a_mark_in_a_given_up_own_file_comes_back_only_from_the_other_machine(
    machines: TwoMachines, drive: Path, peer_had_it: bool
) -> None:
    story = make_fiction("Truyện khôi phục CANARY-PRIVATE")
    machines.sync_both()
    machines.on("desktop")
    before = _record(ENTRY_ENTITY, story.pk)
    name = services.backup_now(now=NOW)
    lost = make_fiction("Truyện trong gói mất")
    assert services.sync_now(now=NOW).sent == 2
    _set_state(story.pk, "nsfw")
    marked = _record(ENTRY_ENTITY, story.pk)
    assert services.sync_now(now=NOW).sent == 3
    if peer_had_it:
        machines.on("laptop")
        services.sync_now(now=NOW)
        assert _state(story.pk) == STATES["nsfw"]
        machines.on("desktop")

    (drive / "desktop-000002.age").unlink()
    machines.restore_desktop(name, give_up=True)

    assert not Entry.objects.filter(pk=lost.pk).exists()
    assert _record(ENTRY_ENTITY, story.pk) == before
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()

    machines.sync_both()
    services.sync_now(now=NOW)  # a sync sends before it receives: what goes back leaves now
    machines.on("desktop")
    services.sync_now(now=NOW)
    assert _record(ENTRY_ENTITY, story.pk) == (marked if peer_had_it else before)
    assert Entry.objects.filter(pk=lost.pk).exists() == peer_had_it
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


@pytest.mark.django_db(transaction=True)
def test_a_normal_restore_replays_an_own_mark_without_a_new_change(machines: TwoMachines) -> None:
    story = make_fiction("Truyện chạy lại CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    _set_state(story.pk, "nsfw")
    marked = _record(ENTRY_ENTITY, story.pk)
    assert services.sync_now(now=NOW).sent == 2

    machines.restore_desktop(name)

    assert _record(ENTRY_ENTITY, story.pk) == marked
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert not Conflict.objects.exists()
