"""Recover a lost peer bundle using the sync folder and the writer's current records."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from apps.fiction.tests.factories import T0, make_fiction
from apps.sync import bundle, services
from apps.sync.models import Conflict, GiveUp, ReceivedBundle, SyncProblem, Tombstone
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET, deliver, item, record_now, with_rev
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


def _peer_file(
    drive: Path, sequence: int, *items: dict[str, Any], gives_up: int | None = None
) -> Path:
    path = drive / bundle.bundle_file_name("laptop", sequence)
    path.write_bytes(
        bundle.make_bundle(
            items, machine="laptop", sequence=sequence, now=NOW, secret=SECRET, gives_up=gives_up
        )
    )
    return path


def _sent(drive: Path, sequence: int) -> bundle.Bundle:
    data = (drive / bundle.bundle_file_name("desktop", sequence)).read_bytes()
    return bundle.read_bundle(data, secret=SECRET)


def _edit(
    entry_id: UUID, base: UUID | None, *, earlier: tuple[UUID, ...] = (), **fields: Any
) -> dict[str, Any]:
    record = record_now(ENTRY_ENTITY, entry_id)
    assert record is not None
    record["entry"].update(fields)
    rev = new_id()
    return item(ENTRY_ENTITY, entry_id, base=base, rev=rev, record=with_rev(record, rev),
                earlier=earlier)  # fmt: skip


def _pull_apply() -> None:
    services.pull(now=NOW)
    services.apply_received(now=NOW)


def _ask(sequence: int = 3) -> None:
    services.ask_resend(machine="laptop", sequence=sequence, now=NOW)


@pytest.mark.parametrize("fault", ["missing", "unreadable", "unknown format", "refused"])
def test_recovery_gives_up_the_gap_and_ignores_the_late_file(desktop: Path, fault: str) -> None:
    story = make_fiction("CANARY-PRIVATE")
    services.push(now=NOW)
    deliver(desktop, [], [])
    if fault == "refused":
        _peer_file(desktop, 3, {})
    elif fault == "unreadable":
        _peer_file(desktop, 3).write_bytes(b"damaged")
    elif fault == "unknown format":
        _peer_file(desktop, 3).write_bytes(_peer_file(desktop, 4).read_bytes())
    _peer_file(desktop, 4)
    _peer_file(desktop, 5)
    _pull_apply()
    assert SyncProblem.objects.get(machine="laptop").sequence == 3
    _ask()
    assert services.push(now=NOW) == 2
    assert (_sent(desktop, 2).asks, _sent(desktop, 2).changes) == ({"laptop": 3}, [])
    assert services.push(now=NOW) is None

    resent = _edit(story.pk, None, earlier=(story.rev,), rating=4)
    _peer_file(desktop, 6, resent, gives_up=3)
    assert services.sync_now(now=NOW).applied == 1
    given_up = ReceivedBundle.objects.filter(machine="laptop", given_up_at=NOW, applied_at=NOW)
    assert set(given_up.values_list("sequence", flat=True)) == {3, 4, 5}
    assert not SyncProblem.objects.exists()
    assert Entry.objects.get(pk=story.pk).rev == resent["rev"]
    assert not Conflict.objects.exists()
    ask = GiveUp.objects.get(machine="laptop")
    assert (ask.from_sequence, ask.before_sequence, ask.asked_in) == (3, 6, 2)

    _peer_file(desktop, 3, _edit(story.pk, story.rev, rating=1))
    assert services.sync_now(now=NOW).applied == 0
    assert Entry.objects.get(pk=story.pk).rating == 4


def test_an_edit_made_while_waiting_for_the_resend_stays_in_conflict(desktop: Path) -> None:
    story = make_fiction()
    deliver(desktop, [], [])
    _peer_file(desktop, 4)
    _pull_apply()
    _ask()
    resent = _edit(story.pk, None, earlier=(story.rev,), rating=4)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    _peer_file(desktop, 5, resent, gives_up=3)
    _pull_apply()
    assert Entry.objects.get(pk=story.pk).rating == 2
    assert Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True).incoming_item()[
        "rev"
    ] == str(resent["rev"])


def test_a_file_that_arrived_before_the_resend_is_sent_back(desktop: Path) -> None:
    story = make_fiction()
    services.push(now=NOW)
    deliver(desktop, [], [])
    _peer_file(desktop, 4)
    _pull_apply()
    _ask()
    assert services.push(now=NOW) == 2
    late = _edit(story.pk, story.rev, rating=1)
    _peer_file(desktop, 3, late)
    _pull_apply()

    resent = _edit(story.pk, None, earlier=(story.rev, late["rev"]), rating=4)
    _peer_file(desktop, 5, resent, gives_up=3)
    _pull_apply()
    assert not Conflict.objects.exists()
    assert Entry.objects.get(pk=story.pk).rev == resent["rev"]
    assert not ReceivedBundle.objects.filter(machine="laptop", given_up_at__isnull=False).exists()
    send_back = GiveUp.objects.get(machine="laptop", asked_at__isnull=True)
    assert (send_back.from_sequence, send_back.before_sequence, send_back.resent_in) == (3, 5, None)
    assert services.push(now=NOW) == 3
    send_back.refresh_from_db()
    assert send_back.resent_in == 3
    sent = _sent(desktop, 3)
    assert (sent.gives_up, sent.asks) == (None, {})
    [sent_back] = sent.changes
    assert (sent_back["id"], sent_back["base_rev"], sent_back["rev"]) == (
        str(story.pk),
        None,
        str(resent["rev"]),
    )
    own_history = {
        str(rev)
        for change in SyncChange.objects.filter(entity_id=story.pk)
        for rev in (change.base_rev, change.rev)
        if rev is not None
    }
    assert set(sent_back["earlier_revs"]) == own_history | {str(late["rev"])}
    assert services.push(now=NOW) is None


def test_losing_a_resend_can_be_recovered_with_a_second_ask(desktop: Path) -> None:
    deliver(desktop, [], [])
    _peer_file(desktop, 4)
    _peer_file(desktop, 5)
    _pull_apply()
    _ask()
    assert services.push(now=NOW) == 1
    _peer_file(desktop, 3)
    _peer_file(desktop, 7)  # the first resend, bundle 6, was also lost
    _pull_apply()
    assert SyncProblem.objects.get(machine="laptop").sequence == 6
    request = GiveUp.objects.get(machine="laptop")
    assert (request.from_sequence, request.before_sequence) == (3, None)
    _ask(6)
    assert services.push(now=NOW) == 2
    assert _sent(desktop, 2).asks == {"laptop": 3}
    _peer_file(desktop, 8, gives_up=3)
    _pull_apply()
    assert not SyncProblem.objects.exists()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=8).applied_at == NOW


def test_scan_skips_a_declaration_that_does_not_cover_the_gap(desktop: Path) -> None:
    deliver(desktop, [], [])
    _peer_file(desktop, 4).write_bytes(b"damaged")
    _peer_file(desktop, 5, gives_up=4)
    _pull_apply()
    assert SyncProblem.objects.get(machine="laptop").sequence == 3
    assert not ReceivedBundle.objects.filter(machine="laptop", sequence__gt=2).exists()
    _ask()
    _peer_file(desktop, 6, gives_up=3)
    _pull_apply()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=6).applied_at == NOW
    assert not SyncProblem.objects.exists()


def test_writer_records_asks_on_receipt_and_resends_current_state(
    desktop: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first = make_fiction("CANARY-PRIVATE first")
    assert services.push(now=NOW) == 1
    second = make_fiction("CANARY-PRIVATE second")
    assert services.push(now=NOW) == 2
    deliver(desktop, [], asks={"desktop": 9})
    assert "9" in caplog.text
    assert services.push(now=NOW) is None
    deliver(desktop, [{}], asks={"desktop": 2})
    deliver(desktop, [], asks={"desktop": 1})
    assert GiveUp.objects.get(machine="desktop").from_sequence == 1
    peer_only_rev = new_id()
    peer_edit = _edit(first.pk, first.rev, earlier=(peer_only_rev,), rating=3)
    # The ask in the refused bundle still reached the writer before apply.
    services.apply_received(now=NOW)
    deliver(desktop, [peer_edit], gives_up=2)
    services.apply_received(now=NOW)
    assert Entry.objects.get(pk=first.pk).rev == peer_edit["rev"]
    vault.set_rating(first.pk, mode=PRIVATE, rating=5, now=T0)
    third = make_fiction("CANARY-PRIVATE unsent")

    assert services.push(now=NOW) == 3
    sent = _sent(desktop, 3)
    assert (sent.gives_up, sent.asks) == (1, {})
    by_id = {change["id"]: change for change in sent.changes}
    assert set(by_id) == set(map(str, (first.pk, second.pk, third.pk)))
    updated = by_id[str(first.pk)]
    assert updated["base_rev"] is None
    assert updated["record"]["entry"]["rating"] == 5
    assert {str(first.rev), str(peer_edit["rev"]), str(peer_only_rev)} <= set(
        updated["earlier_revs"]
    )
    assert set(SyncChange.objects.values_list("bundle", flat=True)) == {3}
    assert services.push(now=NOW) is None


def test_a_given_up_waiting_hide_becomes_a_local_edit(desktop: Path) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    services.push(now=NOW)
    deliver(desktop, [], [])
    hide = _edit(story.pk, story.rev, nsfw=True)
    file = _peer_file(desktop, 3, hide, {})
    _pull_apply()
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    file.unlink()
    _ask()
    _peer_file(desktop, 4, gives_up=3)
    _pull_apply()

    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=3)
    assert (waiting.given_up_at, waiting.applied_at, waiting.pending_hides) == (NOW, NOW, {})
    here = Entry.objects.get(pk=story.pk)
    assert here.nsfw
    assert here.rev != story.rev
    change = SyncChange.objects.get(entity_id=story.pk, sent_at__isnull=True)
    assert (change.base_rev, change.rev) == (story.rev, here.rev)
    assert services.push(now=NOW) == 2
    [sent] = _sent(desktop, 2).changes
    assert (sent["rev"], sent["record"]["entry"]["nsfw"]) == (str(here.rev), True)


@pytest.mark.parametrize("deleted_by", ["desktop", "laptop"])
def test_resend_includes_the_tombstone_of_a_missing_record(desktop: Path, deleted_by: str) -> None:
    story = make_fiction()
    services.push(now=NOW)
    if deleted_by == "desktop":
        vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
        vault.purge_entry(story.pk, mode=PRIVATE)
        services.push(now=NOW)
        rev = SyncChange.objects.get(entity_id=story.pk, operation="tombstone").rev
    else:
        rev = new_id()
        gone = item(
            ENTRY_ENTITY, story.pk, base=story.rev, rev=rev, record=None, operation="tombstone"
        )
        deliver(desktop, [gone])
        services.apply_received(now=NOW)
        assert Tombstone.objects.get(entity_id=story.pk).rev == rev
    deliver(desktop, [], asks={"desktop": 1})
    sent = services.push(now=NOW)
    assert sent is not None
    [deleted] = _sent(desktop, sent).changes
    assert (deleted["base_rev"], deleted["rev"], deleted["operation"], deleted["record"]) == (
        None,
        str(rev),
        "tombstone",
        None,
    )
    assert str(story.rev) in deleted["earlier_revs"]
