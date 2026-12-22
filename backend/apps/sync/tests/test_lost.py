"""Recover a lost peer bundle using the sync folder and the writer's current records."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from apps.fiction.tests.factories import T0, make_fiction
from apps.sync import bundle, selectors, services
from apps.sync.models import (
    AppliedChange,
    Conflict,
    ConflictKind,
    GiveUp,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
    Tombstone,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET, deliver, forget, item, record_now, with_rev
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, NameLanguage, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


def _peer_file(
    drive: Path,
    sequence: int,
    *items: dict[str, Any],
    gives_up: int | None = None,
    machine: str = "laptop",
) -> Path:
    path = drive / bundle.bundle_file_name(machine, sequence)
    path.write_bytes(
        bundle.make_bundle(
            items, machine=machine, sequence=sequence, now=NOW, secret=SECRET, gives_up=gives_up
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


def _assert_no_local_change(entry_id: UUID) -> None:
    assert not SyncChange.objects.filter(entity_id=entry_id, sent_at__isnull=True).exists()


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
    assert set(given_up.values_list("sequence", flat=True)) == (
        {3, 4, 5} if fault == "refused" else set()
    )
    assert ReceivedBundle.objects.filter(machine="laptop", sequence=6, applied_at=NOW).exists()
    assert not SyncProblem.objects.exists()
    assert record_now(ENTRY_ENTITY, story.pk) == resent["record"]
    assert not Conflict.objects.exists()
    ask = GiveUp.objects.get(machine="laptop", asked_at__isnull=False)
    assert (ask.from_sequence, ask.before_sequence, ask.asked_in) == (3, 6, 2)

    _peer_file(desktop, 3, _edit(story.pk, story.rev, rating=1))
    assert services.sync_now(now=NOW).applied == 0
    assert Entry.objects.get(pk=story.pk).rating == 4


@pytest.mark.parametrize("peer_choice", ["keep", "take"])
def test_an_edit_made_while_waiting_for_the_resend_is_one_conflict(
    desktop: Path, peer_choice: str
) -> None:
    story = make_fiction()
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [])
    _peer_file(desktop, 3, {})
    _peer_file(desktop, 4, _edit(story.pk, story.rev, rating=3))
    resent = _edit(story.pk, None, earlier=(story.rev,), rating=4)
    _pull_apply()
    _ask()
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    edited_rev = Entry.objects.get(pk=story.pk).rev
    assert services.push(now=NOW) == 2
    _peer_file(desktop, 6, resent, gives_up=3)
    _pull_apply()
    assert Entry.objects.get(pk=story.pk).rating == 2
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert conflict.incoming_item()["rev"] == str(resent["rev"])
    assert conflict.local_rev == edited_rev
    assert conflict.kind == ConflictKind.BOTH_EDITED

    choice = _edit(story.pk, edited_rev, rating=4 if peer_choice == "keep" else 2)
    _peer_file(desktop, 7, choice)
    _pull_apply()
    assert record_now(ENTRY_ENTITY, story.pk) == choice["record"]
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    _assert_no_local_change(story.pk)


@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
@pytest.mark.parametrize("kind", [ConflictKind.CLASH, ConflictKind.MISSING_LINK])
def test_an_older_conflict_still_applies_while_a_refused_resend_waits(
    desktop: Path, present: bool, kind: ConflictKind
) -> None:
    story = make_fiction("CANARY-PRIVATE")
    held = _edit(story.pk, story.rev if present else None, rating=2)
    children = held["record"]["children"]
    prereq = None
    blocking_name = None
    if kind == ConflictKind.CLASH:
        other = make_fiction("CANARY-PRIVATE other")
        blocking_name = vault.add_name(
            other.pk, mode=PRIVATE, text="Spare CANARY-PRIVATE", language=NameLanguage.EN,
            primary=False, now=T0,
        )  # fmt: skip
        children["vault.entryname"][0]["id"] = blocking_name.pk
    else:
        group = vault.create_group(mode=PRIVATE, name="Group")
        tag = vault.create_tag(group.pk, mode=PRIVATE, name="Missing tag")
        prereq = item(
            "vault.tag", tag.pk, base=None, rev=tag.rev, record=record_now("vault.tag", tag.pk)
        )
        children["vault.entrytag"] = [{"id": new_id(), "entry_id": story.pk, "tag_id": tag.pk}]
        Tag.objects.filter(pk=tag.pk).delete()
        SyncChange.objects.filter(entity_id=tag.pk).delete()

    later = _edit(story.pk, held["rev"], rating=3)
    refused = _edit(
        story.pk, None, earlier=(story.rev, held["rev"], later["rev"]), rating="invalid"
    )
    if not present:
        forget(story.pk)
    services.push(now=NOW)
    deliver(desktop, [], [held])
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert conflict.kind == kind
    assert Entry.objects.filter(pk=story.pk).exists() == present

    lost = _peer_file(desktop, 3)
    _peer_file(desktop, 4, later)
    assert services.pull(now=NOW) == 2
    lost.unlink()
    services.apply_received(now=NOW)
    _ask()
    _peer_file(desktop, 6, refused, gives_up=3)
    _pull_apply()
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.sequence, problem.kind) == (6, ProblemKind.CANNOT_APPLY)

    if blocking_name is not None:
        vault.remove_name(blocking_name.pk, mode=PRIVATE, now=T0)
    if prereq is not None:
        _peer_file(desktop, 1, prereq, machine="spare")
        services.pull(now=NOW)
    services.apply_received(now=NOW)
    conflict.refresh_from_db()
    assert conflict.closed_at == NOW
    assert record_now(ENTRY_ENTITY, story.pk) == held["record"]
    assert ReceivedBundle.objects.get(machine="laptop", sequence=6).applied_at is None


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
    [problem] = selectors.machine_status(mode=PRIVATE).problems
    assert problem.message == "đã nhờ laptop gửi lại từ gói 3; chờ laptop đồng bộ"
    assert problem.ask_sequence == 6
    request = GiveUp.objects.get(machine="laptop")
    assert (request.from_sequence, request.before_sequence) == (3, None)
    _ask(6)
    assert services.push(now=NOW) == 2
    assert _sent(desktop, 2).asks == {"laptop": 3}
    _peer_file(desktop, 8, gives_up=3)
    _pull_apply()
    assert not SyncProblem.objects.exists()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=8).applied_at == NOW


def test_peer_restoring_past_its_own_loss_gets_its_applied_history_back(desktop: Path) -> None:
    story = make_fiction("CANARY-PRIVATE to send back")
    assert services.push(now=NOW) == 1
    fourth = _edit(story.pk, story.rev, rating=4)
    fifth = _edit(story.pk, fourth["rev"], rating=5)
    deliver(desktop, [], [], [], [fourth], [fifth])
    assert services.apply_received(now=NOW) == 5

    _peer_file(desktop, 6, gives_up=4)
    _pull_apply()

    reply = GiveUp.objects.get(machine="laptop")
    assert (reply.from_sequence, reply.before_sequence, reply.resent_in) == (4, 6, None)
    assert services.push(now=NOW) == 2
    [sent] = _sent(desktop, 2).changes
    assert (sent["id"], sent["base_rev"], sent["rev"]) == (str(story.pk), None, str(fifth["rev"]))
    assert {str(story.rev), str(fourth["rev"])} <= set(sent["earlier_revs"])


def test_a_send_back_lost_again_is_included_in_the_next_resend(desktop: Path) -> None:
    story = make_fiction("CANARY-PRIVATE send-back lost twice")
    assert services.push(now=NOW) == 1
    peer_edit = _edit(story.pk, story.rev, rating=4)
    deliver(desktop, [peer_edit])
    assert services.apply_received(now=NOW) == 1
    _peer_file(desktop, 2, gives_up=1)
    _pull_apply()
    assert services.push(now=NOW) == 2
    [original] = _sent(desktop, 2).changes
    send_back = GiveUp.objects.get(machine="laptop")
    assert send_back.resent_in == 2
    (desktop / "desktop-000002.age").unlink()
    deliver(desktop, [], asks={"desktop": 2})

    assert services.push(now=NOW) == 3

    reply = _sent(desktop, 3)
    assert reply.gives_up == 2
    assert reply.changes == [original]
    send_back.refresh_from_db()
    assert send_back.resent_in == 3


def test_a_resend_replaces_the_older_held_version_in_the_conflict(desktop: Path) -> None:
    story = make_fiction("CANARY-PRIVATE with two edits")
    old = _edit(story.pk, story.rev, rating=3)
    latest = _edit(story.pk, None, earlier=(story.rev, old["rev"]), rating=5)
    vault.set_rating(story.pk, mode=PRIVATE, rating=1, now=T0)
    deliver(desktop, [old])
    assert services.apply_received(now=NOW) == 1
    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.incoming_item()["rev"] == str(old["rev"])

    _peer_file(desktop, 2, latest, gives_up=1)
    _pull_apply()

    [replacement] = Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True)
    assert replacement.incoming_item()["rev"] == str(latest["rev"])
    assert replacement.sequence == 2
    assert Entry.objects.get(pk=story.pk).rating == 1


def test_a_second_give_up_closes_a_refused_resend_until_the_latest_one_applies(
    desktop: Path,
) -> None:
    story = make_fiction()
    assert services.push(now=NOW) == 1
    before = record_now(ENTRY_ENTITY, story.pk)
    deliver(desktop, [], [], [{}], [_edit(story.pk, story.rev, rating=4)])
    _pull_apply()
    _peer_file(desktop, 5, {}, gives_up=3)
    _pull_apply()
    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=5)
    assert waiting.applied_at is None

    _peer_file(desktop, 6, {}, gives_up=5)
    _pull_apply()

    waiting.refresh_from_db()
    assert waiting.given_up_at == NOW
    latest = ReceivedBundle.objects.get(machine="laptop", sequence=6)
    assert latest.applied_at is None
    _peer_file(desktop, 6, gives_up=5)
    assert services.apply_received(now=NOW) == 1
    assert record_now(ENTRY_ENTITY, story.pk) == before  # the edit in 4 was given up
    _assert_no_local_change(story.pk)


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


def test_a_slow_hide_arriving_with_the_resend_does_not_make_a_conflict(desktop: Path) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [])
    _peer_file(desktop, 4)
    _peer_file(desktop, 5)
    _pull_apply()
    _ask()

    late = _edit(story.pk, story.rev, nsfw=True)
    resent = _edit(story.pk, None, earlier=(story.rev, late["rev"]), nsfw=True)
    _peer_file(desktop, 3, late)
    _peer_file(desktop, 6, resent, gives_up=3)
    _pull_apply()
    bundle_three = ReceivedBundle.objects.get(machine="laptop", sequence=3)
    assert (bundle_three.applied_at, bundle_three.given_up_at) == (NOW, None)
    assert record_now(ENTRY_ENTITY, story.pk) == resent["record"]
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()


def test_a_resend_held_for_a_clash_applies_once_the_name_is_free(desktop: Path) -> None:
    story = make_fiction("CANARY-PRIVATE clashing resend")
    other = make_fiction("CANARY-PRIVATE holds the name")
    blocking = vault.add_name(
        other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
        primary=False, now=T0,
    )  # fmt: skip
    resent = _edit(story.pk, None, earlier=(story.rev,), rating=4)
    resent["record"]["children"]["vault.entryname"][0]["id"] = blocking.pk
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [], [{}], [_edit(story.pk, story.rev, rating=3)])
    _pull_apply()
    _peer_file(desktop, 5, resent, gives_up=3)
    _pull_apply()
    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.kind == ConflictKind.CLASH
    assert held.incoming_item()["rev"] == str(resent["rev"])

    vault.remove_name(blocking.pk, mode=PRIVATE, now=T0)
    services.apply_received(now=NOW)
    assert Entry.objects.get(pk=story.pk).rev == resent["rev"]
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    _assert_no_local_change(story.pk)


def test_a_resend_using_a_name_freed_later_in_the_same_bundle_applies(desktop: Path) -> None:
    story = make_fiction("CANARY-PRIVATE public resend", override=Sensitivity.PUBLIC)
    other = make_fiction("CANARY-PRIVATE holds the name")
    blocking = vault.add_name(
        other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
        primary=False, now=T0,
    )  # fmt: skip
    assert services.push(now=NOW) == 1
    free_name = _edit(other.pk, Entry.objects.get(pk=other.pk).rev)
    names = free_name["record"]["children"]["vault.entryname"]
    free_name["record"]["children"]["vault.entryname"] = [
        row for row in names if row["id"] != blocking.pk
    ]
    resent = _edit(story.pk, None, earlier=(story.rev,), rating=4)
    resent["record"]["children"]["vault.entryname"][0]["id"] = blocking.pk
    _peer_file(desktop, 2, resent, free_name, gives_up=1)

    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1

    assert vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=story.pk).rev == resent["rev"]
    assert not Conflict.objects.exists()
    _assert_no_local_change(story.pk)


@pytest.mark.parametrize("edited_here", [True, False], ids=["conflict", "agreed"])
def test_a_resent_tombstone_replaces_the_given_up_edit(desktop: Path, edited_here: bool) -> None:
    story = make_fiction()
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [])
    given_up = _edit(story.pk, story.rev, rating=3)
    _peer_file(desktop, 3, {})
    _peer_file(desktop, 4, given_up)
    _pull_apply()
    _ask()

    if edited_here:
        vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
        edited_rev = Entry.objects.get(pk=story.pk).rev
        assert services.push(now=NOW) == 2
    gone = item(ENTRY_ENTITY, story.pk, base=None, rev=new_id(), record=None,
                operation="tombstone", earlier=(story.rev, given_up["rev"]))  # fmt: skip
    gone["id"] = str(story.pk).upper()  # another spelling accepted by the bundle validator
    _peer_file(desktop, 6, gone, gives_up=3)
    _pull_apply()
    if edited_here:
        conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
        assert conflict.kind == ConflictKind.DELETED_THERE
        assert Entry.objects.get(pk=story.pk).rating == 2
        resolved = _edit(story.pk, edited_rev, rating=5)
        _peer_file(desktop, 7, resolved)
        _pull_apply()
        assert record_now(ENTRY_ENTITY, story.pk) == resolved["record"]
    else:
        assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    _assert_no_local_change(story.pk)


@pytest.mark.parametrize(
    ("outcome", "kind"),
    [
        ("applied", None),
        ("already here", None),
        ("both edited", ConflictKind.BOTH_EDITED),
        ("clash", ConflictKind.CLASH),
        ("missing link", ConflictKind.MISSING_LINK),
        ("deleted there", ConflictKind.DELETED_THERE),
    ],
)
def test_a_resend_after_a_give_up_changes_the_record_only_when_it_applies(
    desktop: Path, outcome: str, kind: ConflictKind | None
) -> None:
    story = make_fiction("CANARY-PRIVATE resent")
    other = make_fiction("CANARY-PRIVATE other")
    given_up = _edit(story.pk, story.rev, rating=3)
    resent = _edit(story.pk, None, earlier=(story.rev, given_up["rev"]), rating=4)
    children = resent["record"]["children"]
    if outcome == "already here":
        resent = item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev,
                      record=record_now(ENTRY_ENTITY, story.pk))  # fmt: skip
    elif outcome == "clash":
        taken = record_now(ENTRY_ENTITY, other.pk)
        assert taken is not None
        children["vault.entryname"][0]["id"] = taken["children"]["vault.entryname"][0]["id"]
    elif outcome == "missing link":
        children["vault.entrytag"] = [{"id": new_id(), "entry_id": story.pk, "tag_id": new_id()}]
    elif outcome == "deleted there":
        resent = item(ENTRY_ENTITY, story.pk, base=None, rev=new_id(), record=None,
                      operation="tombstone", earlier=(story.rev, given_up["rev"]))  # fmt: skip
    if outcome in {"both edited", "deleted there"}:
        vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [], [{}], [given_up])
    _pull_apply()
    before = record_now(ENTRY_ENTITY, story.pk)
    changes_before = SyncChange.objects.count()

    _peer_file(desktop, 5, resent, gives_up=3)
    _pull_apply()

    assert ReceivedBundle.objects.get(machine="laptop", sequence=5).applied_at == NOW
    open_kinds = Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True)
    assert list(open_kinds.values_list("kind", flat=True)) == ([] if kind is None else [kind])
    applied = outcome == "applied"
    assert AppliedChange.objects.filter(entity_id=story.pk).exists() == applied
    assert record_now(ENTRY_ENTITY, story.pk) == (resent["record"] if applied else before)
    assert SyncChange.objects.count() == changes_before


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
