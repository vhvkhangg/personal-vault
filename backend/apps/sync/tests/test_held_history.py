"""An own version held after a restore, and a later one that continues it only through its
history: the other machine sent its records again (docs/modules/sync.md → Catching up after a
restore)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import bundle, selectors, services
from apps.sync.models import Conflict, ConflictClosed, SyncProblem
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
from apps.vault.models import ENTRY_ENTITY, Entry
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db(transaction=True)


@dataclass
class Held:
    """The desktop after restoring a backup that has version X of a story: its own H, made on
    the laptop's P, is held because the bundle that brought P is gone."""

    machines: TwoMachines
    drive: Path
    story: UUID
    x: UUID
    p: UUID
    h: UUID
    laptop_one: bytes


def _rate(story: UUID, rating: int) -> UUID:
    vault.set_rating(story, mode=PRIVATE, rating=rating, now=NOW)
    return Entry.objects.get(pk=story).rev


@pytest.fixture
def held(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Held:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    machines = TwoMachines(settings.DATA_DIR)
    story = make_fiction("Truyện CANARY-PRIVATE")
    services.sync_now(now=NOW)
    backup = services.backup_now(now=NOW)
    machines.on("laptop")
    services.sync_now(now=NOW)
    p = _rate(story.pk, 1)
    machines.sync_both()
    assert Entry.objects.get(pk=story.pk).rev == p
    h = _rate(story.pk, 2)
    services.sync_now(now=NOW)
    laptop_one_path = drive / bundle.bundle_file_name("laptop", 1)
    laptop_one = laptop_one_path.read_bytes()
    laptop_one_path.unlink()

    machines.restore_desktop(backup)

    assert Entry.objects.get(pk=story.pk).rev == story.rev
    conflict = Conflict.objects.get(closed_at__isnull=True)
    assert (conflict.machine, conflict.incoming_item()["rev"]) == ("desktop", str(h))
    return Held(machines, drive, story.pk, story.rev, p, h, laptop_one)


def _rate_three(story: UUID) -> UUID:
    return _rate(story, 3)


def _mark_nsfw(story: UUID) -> UUID:
    return vault.set_nsfw(story, mode=PRIVATE, nsfw=True, now=NOW).rev


def _laptop_continues_and_sends_again(
    held: Held, *, edit: Callable[[UUID], UUID] = _rate_three
) -> UUID:
    """The laptop edits H into T; the desktop asks it to send what was lost again, so T comes
    with no base and the history X, P, H."""
    # Bundle 1 vanishes behind bundle 2 so the laptop does not declare it gone before the ask.
    laptop_one = held.drive / bundle.bundle_file_name("laptop", 1)
    laptop_one.write_bytes(held.laptop_one)
    held.machines.on("laptop")
    services.sync_now(now=NOW)
    assert Entry.objects.get(pk=held.story).rev == held.h
    t = edit(held.story)
    services.sync_now(now=NOW)
    laptop_one.unlink()
    held.machines.on("desktop")
    services.sync_now(now=NOW)
    services.ask_resend(machine="laptop", sequence=1, now=NOW)
    held.machines.sync_both()
    held.machines.sync_both()
    return t


def test_a_version_sent_again_that_applies_closes_the_held_one_in_its_history(held: Held) -> None:
    t = _laptop_continues_and_sends_again(held)

    assert Entry.objects.get(pk=held.story).rev == t
    conflict = Conflict.objects.get()
    assert conflict.closed_how == ConflictClosed.RESOLVED_THERE
    assert not SyncProblem.objects.exists()


def test_a_version_sent_again_that_conflicts_takes_the_slot_of_the_held_one(held: Held) -> None:
    here = _rate(held.story, 5)  # the desktop goes on from X, before T arrives

    t = _laptop_continues_and_sends_again(held)

    assert Entry.objects.get(pk=held.story).rev == here
    conflict = Conflict.objects.get(closed_at__isnull=True)
    waiting = conflict.incoming_item()
    assert (conflict.machine, waiting["rev"]) == ("laptop", str(t))
    assert waiting["base_rev"] is None  # as it came, not where the held one started
    assert set(waiting["earlier_revs"]) >= {str(rev) for rev in (held.x, held.p, held.h)}


def test_an_nsfw_version_that_takes_the_slot_hides_the_conflict_without_the_pin(
    held: Held,
) -> None:
    _rate(held.story, 5)
    slot = Conflict.objects.get(closed_at__isnull=True)
    assert selectors.get_conflict(slot.pk, mode=PUBLIC) == slot  # H is not NSFW
    assert not selectors.has_hidden_conflict(mode=PUBLIC)

    t = _laptop_continues_and_sends_again(held, edit=_mark_nsfw)

    slot = Conflict.objects.get(closed_at__isnull=True)
    assert slot.incoming_item()["rev"] == str(t)
    assert Entry.objects.get(pk=held.story).nsfw  # the version waits, its mark does not
    assert selectors.get_conflict(slot.pk, mode=PRIVATE) == slot
    assert selectors.get_conflict(slot.pk, mode=PUBLIC) is None
    assert selectors.has_hidden_conflict(mode=PUBLIC)


@pytest.mark.parametrize("applies", [True, False])
def test_an_own_bundle_sent_again_continues_the_held_version_in_its_history(
    keys: FakeKeys, drive: Path, applies: bool
) -> None:
    """Replayed after a restore: H on a version that is gone, then T with H in its history."""
    keys.set(SECRET)
    services.set_machine_name("desktop")
    story = make_fiction("Truyện CANARY-PRIVATE")
    services.sync_now(now=NOW)
    record = record_now(ENTRY_ENTITY, story.pk)
    assert record is not None
    here = story.rev if applies else _rate(story.pk, 5)
    p, h, t = uuid4(), uuid4(), uuid4()
    for number, base, rev, earlier in ((2, p, h, []), (3, None, t, [story.rev, p, h])):
        change = item(ENTRY_ENTITY, story.pk, base=base, rev=rev, earlier=earlier,
                      record=with_rev(record, rev))  # fmt: skip
        data = bundle.make_bundle(
            [change], machine="desktop", sequence=number, now=NOW, secret=SECRET
        )
        (drive / bundle.bundle_file_name("desktop", number)).write_bytes(data)

    assert services.sync_now(now=NOW).applied == 2

    assert Entry.objects.get(pk=story.pk).rev == (t if applies else here)
    conflict = Conflict.objects.get()
    assert conflict.incoming_item()["rev"] == str(h if applies else t)
    assert conflict.closed_how == (ConflictClosed.RESOLVED_THERE if applies else "")


@pytest.mark.parametrize("applies", [True, False])
def test_a_sibling_without_the_held_version_in_its_history_leaves_the_slot(
    held: Held, drive: Path, applies: bool
) -> None:
    record = record_now(ENTRY_ENTITY, held.story)
    assert record is not None
    sibling = uuid4()
    slot = Conflict.objects.filter(closed_at__isnull=True).values("machine", "incoming")
    before = slot.get()
    history = [held.x, held.p] if applies else [held.p]
    deliver(drive, [item(ENTRY_ENTITY, held.story, base=None, rev=sibling, earlier=history,
                         record=with_rev(record, sibling))])  # fmt: skip

    assert services.apply_received(now=NOW) == 1

    assert Entry.objects.get(pk=held.story).rev == (sibling if applies else held.x)
    assert slot.get() == before
