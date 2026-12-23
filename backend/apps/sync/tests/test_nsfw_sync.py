"""The NSFW mark travels as a field like any other: nothing hides a record before its change
applies, and a chosen version is exactly that version (docs/modules/sync.md)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pytest_django.fixtures import Settings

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
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange
from shared.ids import new_id
from shared.privacy import PrivacyMode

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
    settings.APP_PORT = 0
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
        here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest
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


# --- both edited: nothing changes while it waits, then exactly the chosen version --------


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
    ours = _record(ENTRY_ENTITY, story.pk)
    services.sync_now(now=NOW)

    assert _open_conflict(story.pk).kind == ConflictKind.BOTH_EDITED
    assert _record(ENTRY_ENTITY, story.pk) == ours

    _choose(story.pk, choice)
    chosen = _record(ENTRY_ENTITY, story.pk)
    assert _without_rev(chosen) == _without_rev(ours if choice == "keep" else theirs)
    assert _state(story.pk) == STATES[here if choice == "keep" else there]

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
        assert _record(ENTRY_ENTITY, story.pk) == here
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
        assert _record(ENTRY_ENTITY, story.pk) == ours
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
