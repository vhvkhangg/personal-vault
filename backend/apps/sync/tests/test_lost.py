"""Recover a lost peer bundle using the sync folder and the writer's current records."""

from __future__ import annotations

from itertools import product
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from apps.fiction.tests.factories import T0, make_fiction
from apps.media import errors as media_errors
from apps.media import selectors as media_selectors
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import private_picture, upload
from apps.people.models import PersonRole
from apps.people.tests.factories import make_person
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


def _hide(entry_id: UUID, *, base: UUID, nsfw: bool) -> dict[str, Any]:
    override = Sensitivity.PUBLIC if nsfw else Sensitivity.PRIVATE
    return _edit(entry_id, base, nsfw=nsfw, sensitivity_override=override)


def _assert_taken_hide_pushed(drive: Path, entry_id: UUID, *, base: UUID, nsfw: bool) -> None:
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=entry_id).exists()
    here = Entry.objects.get(pk=entry_id)
    [change] = SyncChange.objects.filter(entity_id=entry_id, sent_at__isnull=True)
    assert here.rev != base
    assert (change.base_rev, change.rev) == (base, here.rev)
    sent_at = services.push(now=NOW)
    assert sent_at is not None
    [sent] = [row for row in _sent(drive, sent_at).changes if row["id"] == str(entry_id)]
    assert (sent["base_rev"], sent["rev"]) == (str(base), str(here.rev))
    assert sent["record"]["entry"]["nsfw"] is nsfw
    if not nsfw:
        assert sent["record"]["entry"]["sensitivity_override"] == Sensitivity.PRIVATE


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


@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
@pytest.mark.parametrize("peer_choice", ["keep", "take"])
def test_an_edit_made_while_waiting_for_the_resend_stays_hidden_in_conflict(
    desktop: Path, nsfw: bool, peer_choice: str
) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [])
    _peer_file(desktop, 3, {})
    _peer_file(desktop, 4, _hide(story.pk, base=story.rev, nsfw=nsfw))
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
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()

    choice = _edit(story.pk, edited_rev, rating=4 if peer_choice == "keep" else 2,
                   nsfw=False, sensitivity_override=Sensitivity.PUBLIC)  # fmt: skip
    _peer_file(desktop, 7, choice)
    _pull_apply()
    _assert_taken_hide_pushed(desktop, story.pk, base=edited_rev, nsfw=nsfw)


@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
@pytest.mark.parametrize("kind", [ConflictKind.CLASH, ConflictKind.MISSING_LINK])
def test_a_refused_resend_keeps_the_hide_when_an_older_public_conflict_applies(
    desktop: Path, nsfw: bool, present: bool, kind: ConflictKind
) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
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

    hide = _hide(story.pk, base=held["rev"], nsfw=nsfw)
    refused = _edit(story.pk, None, earlier=(story.rev, held["rev"], hide["rev"]), rating="invalid")
    if not present:
        forget(story.pk)
    services.push(now=NOW)
    deliver(desktop, [], [held])
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert conflict.kind == kind
    assert Entry.objects.filter(pk=story.pk).exists() == present

    lost = _peer_file(desktop, 3)
    _peer_file(desktop, 4, hide)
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
    assert Entry.objects.get(pk=story.pk).rev == held["rev"]
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    resend = ReceivedBundle.objects.get(machine="laptop", sequence=6)
    assert resend.pending_hides == {str(story.pk): nsfw}
    assert resend.applied_at is None
    with pytest.raises(vault.UnhideWaitsForHide):
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=T0
        )


@pytest.mark.parametrize("older", [True, False])
@pytest.mark.parametrize("later", [True, False])
@pytest.mark.parametrize("resent", [True, False])
def test_the_resend_keeps_the_strictest_hide_from_the_given_up_bundles(
    desktop: Path, older: bool, later: bool, resent: bool
) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    deliver(desktop, [], [])
    _peer_file(desktop, 3, {})
    first = _hide(story.pk, base=story.rev, nsfw=older)
    second = _hide(story.pk, base=first["rev"], nsfw=later)
    _peer_file(desktop, 4, first)
    _peer_file(desktop, 5, second)
    _pull_apply()
    _ask()
    _peer_file(desktop, 6, _hide(story.pk, base=second["rev"], nsfw=resent), gives_up=3)

    services.pull(now=NOW)

    resend = ReceivedBundle.objects.get(machine="laptop", sequence=6)
    assert resend.pending_hides == {str(story.pk): older or later or resent}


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


@pytest.mark.parametrize("resolution", ["retry", "take there"])
def test_a_give_up_keeps_the_hide_until_the_absent_entry_is_written(
    desktop: Path, resolution: str
) -> None:
    story = make_fiction(
        "CANARY-PRIVATE absent until the clash clears", override=Sensitivity.PUBLIC
    )
    other = make_fiction("CANARY-PRIVATE blocks a name")
    blocking = vault.add_name(
        other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
        primary=False, now=T0,
    )  # fmt: skip
    held = _edit(story.pk, None, rating=2)
    held["record"]["children"]["vault.entryname"][0]["id"] = blocking.pk
    hide = _hide(story.pk, base=held["rev"], nsfw=True)
    forget(story.pk)
    deliver(desktop, [], [held], [{}], [hide])
    assert services.apply_received(now=NOW) == 2
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert conflict.kind == ConflictKind.CLASH
    assert not Entry.objects.filter(pk=story.pk).exists()
    _peer_file(desktop, 5, gives_up=3)

    _pull_apply()

    resend = ReceivedBundle.objects.get(machine="laptop", sequence=5)
    assert resend.applied_at == NOW
    assert resend.pending_hides == {str(story.pk): True}
    vault.remove_name(blocking.pk, mode=PRIVATE, now=T0)
    pending = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    base = held["rev"]
    if resolution == "retry":
        services.apply_received(now=NOW)
    else:
        detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
        assert detail is not None
        seen = services.Seen(here=detail.here_rev, there=detail.there_rev)
        services.take_there(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)
        base = pending.get(base_rev=base).rev

    public = vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk)
    assert not public.exists()
    resend.refresh_from_db()
    assert resend.pending_hides == {}
    later = _edit(story.pk, base, rating=4, nsfw=False, sensitivity_override=Sensitivity.PUBLIC)
    _peer_file(desktop, 6, later)
    _pull_apply()

    assert not public.exists()
    here = Entry.objects.get(pk=story.pk)
    assert here.nsfw
    assert here.rev != base
    hide_change = pending.get(base_rev=base)
    assert hide_change.rev == here.rev
    assert pending.count() == (1 if resolution == "retry" else 2)
    assert services.push(now=NOW) == 1
    [sent] = [change for change in _sent(desktop, 1).changes if change["id"] == str(story.pk)]
    assert sent["base_rev"] == str(held["rev"])
    assert sent["rev"] == str(hide_change.rev)
    assert sent["record"]["entry"]["nsfw"] is True
    if resolution == "take there":
        assert sent["earlier_revs"] == [str(base)]
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW)
    assert public.exists()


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


def test_a_second_give_up_moves_the_hide_again_until_the_latest_resend_applies(
    desktop: Path,
) -> None:
    story = make_fiction("CANARY-PRIVATE waiting hide twice", override=Sensitivity.PUBLIC)
    hide = _hide(story.pk, base=story.rev, nsfw=True)
    deliver(desktop, [], [], [{}], [hide])
    _pull_apply()
    _peer_file(desktop, 5, {}, gives_up=3)
    _pull_apply()
    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=5)
    assert waiting.applied_at is None
    assert waiting.pending_hides == {str(story.pk): True}
    assert waiting.taken_hides == waiting.pending_hides

    _peer_file(desktop, 6, {}, gives_up=5)
    _pull_apply()

    waiting.refresh_from_db()
    assert waiting.given_up_at == NOW
    assert waiting.taken_hides == waiting.pending_hides == {}
    latest = ReceivedBundle.objects.get(machine="laptop", sequence=6)
    assert latest.applied_at is None
    assert latest.pending_hides == {str(story.pk): True}
    assert latest.taken_hides == latest.pending_hides
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    with pytest.raises(vault.UnhideWaitsForHide):
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=T0
        )
    _peer_file(desktop, 6, gives_up=5)
    assert services.apply_received(now=NOW) == 1
    latest.refresh_from_db()
    assert latest.taken_hides == latest.pending_hides == {}
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=T0)
    assert vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()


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


@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
@pytest.mark.parametrize("resend", ["omitted", "public", "hidden"])
def test_a_given_up_waiting_hide_follows_the_resend(
    desktop: Path, nsfw: bool, present: bool, resend: str
) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    services.push(now=NOW)
    deliver(desktop, [], [])
    hidden_override = Sensitivity.PUBLIC if nsfw else Sensitivity.PRIVATE
    hide = _edit(story.pk, story.rev, nsfw=nsfw, sensitivity_override=hidden_override)
    resent = _edit(
        story.pk,
        None,
        earlier=(story.rev, hide["rev"]),
        nsfw=nsfw and resend == "hidden",
        sensitivity_override=hidden_override if resend == "hidden" else Sensitivity.PUBLIC,
    )
    if not present:
        forget(story.pk)
    _peer_file(desktop, 3, {})
    _peer_file(desktop, 4, hide)
    _pull_apply()
    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=4)
    assert waiting.pending_hides == {str(story.pk): nsfw}
    _ask()
    items = [] if resend == "omitted" else [resent]
    _peer_file(desktop, 6, *items, gives_up=3)

    services.pull(now=NOW)
    waiting.refresh_from_db()
    assert (waiting.given_up_at, waiting.applied_at, waiting.pending_hides) == (NOW, NOW, {})
    assert ReceivedBundle.objects.get(machine="laptop", sequence=6).pending_hides == {
        str(story.pk): nsfw
    }
    public = vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk)
    assert not public.exists()
    assert Entry.objects.filter(pk=story.pk).exists() == present
    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()

    pending = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    if resend == "hidden":
        assert record_now(ENTRY_ENTITY, story.pk) == resent["record"]
        assert not public.exists()
        assert not pending.exists()
    elif resend == "public":
        assert not public.exists()
        here = Entry.objects.get(pk=story.pk)
        change = pending.get()
        assert (change.base_rev, change.rev) == (resent["rev"], here.rev)
        assert (here.nsfw, here.sensitivity_override) == (nsfw, hidden_override)
    elif not present:
        assert not Entry.objects.filter(pk=story.pk).exists()
        assert not pending.exists()
    else:
        assert not public.exists()
        here = Entry.objects.get(pk=story.pk)
        assert here.rev != story.rev
        change = pending.get()
        assert (change.base_rev, change.rev) == (story.rev, here.rev)
        assert services.push(now=NOW) == 2
        [sent] = _sent(desktop, 2).changes
        assert sent["rev"] == str(here.rev)
        sent_entry = sent["record"]["entry"]
        assert (sent_entry["nsfw"], sent_entry["sensitivity_override"]) == (nsfw, hidden_override)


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


@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
def test_a_skipped_public_resend_records_the_taken_hide(desktop: Path, nsfw: bool) -> None:
    story = make_fiction("CANARY-PRIVATE skipped resend", override=Sensitivity.PUBLIC)
    public = record_now(ENTRY_ENTITY, story.pk)
    assert public is not None
    skipped = item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=public)
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [], [{}], [_hide(story.pk, base=story.rev, nsfw=nsfw)])
    _pull_apply()
    _peer_file(desktop, 5, skipped, gives_up=3)
    _pull_apply()
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()

    later = _edit(
        story.pk, story.rev, rating=4, nsfw=False, sensitivity_override=Sensitivity.PUBLIC
    )
    _peer_file(desktop, 6, later)
    _pull_apply()
    _assert_taken_hide_pushed(desktop, story.pk, base=story.rev, nsfw=nsfw)


@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
def test_a_public_resend_held_for_a_clash_records_the_taken_hide(desktop: Path, nsfw: bool) -> None:
    story = make_fiction("CANARY-PRIVATE clashing resend", override=Sensitivity.PUBLIC)
    other = make_fiction("CANARY-PRIVATE holds the name")
    blocking = vault.add_name(
        other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
        primary=False, now=T0,
    )  # fmt: skip
    resent = _edit(story.pk, None, earlier=(story.rev,), rating=4)
    resent["record"]["children"]["vault.entryname"][0]["id"] = blocking.pk
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [], [{}], [_hide(story.pk, base=story.rev, nsfw=nsfw)])
    _pull_apply()
    _peer_file(desktop, 5, resent, gives_up=3)
    _pull_apply()
    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.incoming_item()["rev"] == str(resent["rev"])

    vault.remove_name(blocking.pk, mode=PRIVATE, now=T0)
    services.apply_received(now=NOW)
    _assert_taken_hide_pushed(desktop, story.pk, base=story.rev, nsfw=nsfw)


@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
@pytest.mark.parametrize("outcome", ["skip", "conflict"])
def test_a_hidden_resend_honours_the_taken_hide(desktop: Path, nsfw: bool, outcome: str) -> None:
    story = make_fiction("CANARY-PRIVATE honoured resend", override=Sensitivity.PUBLIC)
    assert services.push(now=NOW) == 1
    resent = _hide(story.pk, base=story.rev, nsfw=nsfw)
    if outcome == "skip":
        resent["base_rev"] = None
        resent["rev"] = story.rev
        with_rev(resent["record"], story.rev)
        here_rev = story.rev
    else:
        vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
        here_rev = Entry.objects.get(pk=story.pk).rev
        assert services.push(now=NOW) == 2
    deliver(desktop, [], [], [{}], [_hide(story.pk, base=story.rev, nsfw=nsfw)])
    _pull_apply()
    _peer_file(desktop, 5, resent, gives_up=3)
    _pull_apply()

    held = Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True)
    assert held.exists() == (outcome == "conflict")
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=story.pk).rev == here_rev
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()


@pytest.mark.parametrize("nsfw", [True, False], ids=["taken-nsfw", "taken-private"])
@pytest.mark.parametrize(
    ("version", "outcome"),
    [
        *product(
            ("nsfw", "override", "module-default", "public"),
            ("apply", "skip", "both-edited", "clash", "missing-link"),
        ),
        *product(("tombstone",), ("apply", "skip", "deleted-there")),
        ("omitted", "no-item"),
    ],
)
def test_taken_hide_honour_uses_the_incoming_version_for_every_outcome(
    desktop: Path, nsfw: bool, version: str, outcome: str,
) -> None:  # fmt: skip
    person = make_person("CANARY-PRIVATE taken hide matrix")
    public = record_now(ENTRY_ENTITY, person.pk)
    assert public is not None
    earlier = person.rev
    if outcome in {"both-edited", "deleted-there"}:
        vault.set_rating(person.pk, mode=PRIVATE, rating=2, now=T0)
    here_rev = Entry.objects.get(pk=person.pk).rev
    rev = here_rev if outcome == "skip" else new_id()
    resent = _edit(person.pk, earlier, rating=4, nsfw=version == "nsfw")
    resent["rev"] = rev
    with_rev(resent["record"], rev)
    if version == "override":
        resent["record"]["entry"]["sensitivity_override"] = Sensitivity.PRIVATE
    if version == "module-default":
        resent["record"]["module"]["row"]["role"] = PersonRole.ACQUAINTANCE
        resent["record"]["entry"]["sensitivity_override"] = None
    if outcome == "clash":
        other = make_fiction("CANARY-PRIVATE name holder")
        blocker = vault.add_name(
            other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
            primary=False, now=T0,
        )  # fmt: skip
        resent["record"]["children"]["vault.entryname"][0]["id"] = blocker.pk
    if outcome == "missing-link":
        resent["record"]["children"]["vault.entrytag"] = [
            {"id": new_id(), "entry_id": person.pk, "tag_id": new_id()}
        ]
    take = _hide(person.pk, base=earlier, nsfw=nsfw)
    assert services.push(now=NOW) == 1
    if version == "tombstone":
        resent = item(ENTRY_ENTITY, person.pk, base=earlier, rev=new_id(), record=None,
                      operation="tombstone")  # fmt: skip
        if outcome == "skip":
            forget(person.pk)
    deliver(desktop, [], [], [{}], [take])
    _pull_apply()
    items = [] if version == "omitted" else [resent]
    _peer_file(desktop, 5, *items, gives_up=3)

    visible = vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=person.pk)
    assert services.pull(now=NOW) == 1
    assert not visible.exists()
    assert services.apply_received(now=NOW) == 1
    assert not visible.exists()
    assert AppliedChange.objects.filter(sequence=5, entity_id=person.pk).exists() == (
        outcome == "apply"
    )
    confirmed_private = version == "override" or (
        version == "module-default" and outcome != "clash"
    )
    honoured = version == "nsfw" or (not nsfw and confirmed_private)
    conflicts = Conflict.objects.filter(entity_id=person.pk, closed_at__isnull=True)
    if outcome in {"both-edited", "clash", "missing-link", "deleted-there"}:
        expected_kind = {
            "both-edited": ConflictKind.BOTH_EDITED,
            "clash": ConflictKind.CLASH,
            "missing-link": ConflictKind.MISSING_LINK,
            "deleted-there": ConflictKind.DELETED_THERE,
        }[outcome]
        if not honoured and outcome in {"clash", "missing-link"}:
            expected_kind = ConflictKind.BOTH_EDITED  # retry sees the new local revision
        assert conflicts.get().kind == expected_kind
    else:
        assert not conflicts.exists()

    base = resent["rev"] if outcome == "apply" else here_rev
    if version == "tombstone" and outcome in {"apply", "skip"}:
        # The hide follows the tombstone until the entry comes back.
        assert not Entry.objects.filter(pk=person.pk).exists()
        receipt = ReceivedBundle.objects.get(machine="laptop", sequence=5)
        assert receipt.pending_hides == {str(person.pk): nsfw}
        base = new_id()
        restored = item(ENTRY_ENTITY, person.pk, base=resent["rev"] if outcome == "apply" else None,
                        rev=base, record=with_rev(public, base))  # fmt: skip
        deliver(desktop, [restored])
        assert services.apply_received(now=NOW) == 1
    assert not visible.exists()
    pending = SyncChange.objects.filter(entity_id=person.pk, sent_at__isnull=True)
    if honoured:
        assert not pending.exists()
    else:
        [change] = pending
        after = Entry.objects.get(pk=person.pk)
        assert (change.base_rev, change.rev) == (base, after.rev)
        assert after.nsfw is nsfw
        if not nsfw:
            assert after.sensitivity_override == Sensitivity.PRIVATE


@pytest.mark.parametrize("provisional", ["held-successor", "waiting-bundle"])
def test_an_absent_entry_records_a_taken_hide_with_provisional_hides_in_the_stream(
    desktop: Path, provisional: str,
) -> None:  # fmt: skip
    story = make_fiction("CANARY-PRIVATE absent until a send-back", override=Sensitivity.PUBLIC)
    other = make_fiction("CANARY-PRIVATE name holder")
    blocker = vault.add_name(
        other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
        primary=False, now=T0,
    )  # fmt: skip
    returned = _edit(story.pk, None, rating=2)
    successor = _edit(story.pk, returned["rev"], rating=4)
    successor["record"]["children"]["vault.entryname"][0]["id"] = blocker.pk
    hide = _hide(story.pk, base=story.rev, nsfw=False)
    forget(story.pk)
    deliver(desktop, [successor] if provisional == "held-successor" else [], [{}], [hide])
    _pull_apply()
    _peer_file(desktop, 4, gives_up=2)
    _pull_apply()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=4).pending_hides == {
        str(story.pk): False
    }

    if provisional == "waiting-bundle":
        returned["record"]["entry"]["sensitivity_override"] = Sensitivity.PRIVATE
        _peer_file(desktop, 5, {}, successor)  # refusal keeps the provisional hide waiting
        _peer_file(desktop, 1, returned, machine="spare")
    else:
        _peer_file(desktop, 5, returned)
    _pull_apply()
    vault.remove_name(blocker.pk, mode=PRIVATE, now=T0)
    services.apply_received(now=NOW)

    _assert_taken_hide_pushed(desktop, story.pk, base=returned["rev"], nsfw=False)


def test_a_resends_own_trial_write_hide_is_not_saved_as_a_local_change(desktop: Path) -> None:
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
    receipt = ReceivedBundle.objects.get(machine="laptop", sequence=2)
    assert receipt.pending_hides[str(story.pk)] is False  # the name still clashes at receipt
    assert receipt.taken_hides == {}
    assert services.apply_received(now=NOW) == 1

    assert vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=story.pk).rev == resent["rev"]
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()


@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
@pytest.mark.parametrize("edited_here", [True, False], ids=["conflict", "agreed"])
def test_a_resent_tombstone_covers_the_waiting_hide(
    desktop: Path, nsfw: bool, edited_here: bool
) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.push(now=NOW) == 1
    deliver(desktop, [], [])
    hide = _hide(story.pk, base=story.rev, nsfw=nsfw)
    _peer_file(desktop, 3, {})
    _peer_file(desktop, 4, hide)
    _pull_apply()
    _ask()

    if edited_here:
        vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
        edited_rev = Entry.objects.get(pk=story.pk).rev
        assert services.push(now=NOW) == 2
    gone = item(ENTRY_ENTITY, story.pk, base=None, rev=new_id(), record=None,
                operation="tombstone", earlier=(story.rev, hide["rev"]))  # fmt: skip
    gone["id"] = str(story.pk).upper()  # another spelling accepted by the bundle validator
    _peer_file(desktop, 6, gone, gives_up=3)
    services.pull(now=NOW)
    assert ReceivedBundle.objects.get(machine="laptop", sequence=6).pending_hides == {
        str(story.pk): nsfw
    }
    _pull_apply()
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    if edited_here:
        conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
        assert conflict.kind == ConflictKind.DELETED_THERE
        assert Entry.objects.get(pk=story.pk).rating == 2
        resolved = _edit(story.pk, edited_rev, nsfw=False, sensitivity_override=Sensitivity.PUBLIC)
        _peer_file(desktop, 7, resolved)
        _pull_apply()
        _assert_taken_hide_pushed(desktop, story.pk, base=edited_rev, nsfw=nsfw)
        return
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()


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


@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
@pytest.mark.parametrize("resend", ["omitted", "public", "hidden"])
def test_a_given_up_waiting_image_hide_follows_the_resend(
    desktop: Path, present: bool, resend: str
) -> None:
    media_entity = "media.media"
    story = make_fiction("Truyện có ảnh chờ gửi lại CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    original_rev = photo.rev
    services.push(now=NOW)
    deliver(desktop, [], [])

    def media_edit(
        base: UUID | None, *, earlier: tuple[UUID, ...] = (), is_private: bool, is_primary: bool
    ) -> dict[str, Any]:
        record = record_now(media_entity, photo.pk)
        assert record is not None
        record["row"]["is_private"] = is_private
        record["row"]["is_primary"] = is_primary
        rev = new_id()
        return item(
            media_entity,
            photo.pk,
            base=base,
            rev=rev,
            record=with_rev(record, rev),
            earlier=earlier,
        )

    hide = media_edit(original_rev, is_private=True, is_primary=False)
    resent = media_edit(
        None,
        earlier=(original_rev, hide["rev"]),
        is_private=resend == "hidden",
        is_primary=resend == "public",
    )
    late_arrival = media_edit(None, is_private=False, is_primary=True)
    if not present:
        Media.objects.filter(pk=photo.pk).delete()
        SyncChange.objects.filter(entity_id=photo.pk).delete()

    _peer_file(desktop, 3, {})
    _peer_file(desktop, 4, hide)
    _pull_apply()
    key = f"{media_entity}:{photo.pk}"
    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=4)
    assert waiting.pending_hides == {key: False}
    _ask()
    items = [] if resend == "omitted" else [resent]
    _peer_file(desktop, 6, *items, gives_up=3)

    services.pull(now=NOW)
    waiting.refresh_from_db()
    assert (waiting.given_up_at, waiting.applied_at, waiting.pending_hides) == (NOW, NOW, {})
    replacement = ReceivedBundle.objects.get(machine="laptop", sequence=6)
    assert replacement.pending_hides == {key: False}
    assert replacement.taken_hides == {key: False}
    if present:
        with pytest.raises(media_errors.MediaUnhideWaitsForHide):
            media_services.set_private(photo.pk, mode=PRIVATE, private=False)

    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    pending = SyncChange.objects.filter(entity_id=photo.pk, sent_at__isnull=True)

    if resend == "hidden":
        saved = Media.objects.get(pk=photo.pk)
        assert (saved.is_private, saved.is_primary, saved.rev) == (True, False, resent["rev"])
        assert not pending.exists()
    elif resend == "public":
        saved = Media.objects.get(pk=photo.pk)
        assert (saved.is_private, saved.is_primary) == (True, False)
        change = pending.get()
        assert (change.base_rev, change.rev) == (resent["rev"], saved.rev)
        assert photo.pk not in [
            row.pk for row in media_selectors.list_media(story.pk, mode=PrivacyMode.PUBLIC)
        ]
    elif not present:
        assert not Media.objects.filter(pk=photo.pk).exists()
        replacement.refresh_from_db()
        assert replacement.pending_hides == {key: False}
        # Once the absent image arrives later, the kept hide hides it and records a local change.
        _peer_file(desktop, 7, late_arrival)
        _pull_apply()
        saved = Media.objects.get(pk=photo.pk)
        assert (saved.is_private, saved.is_primary) == (True, False)
        change = pending.get()
        assert (change.base_rev, change.rev) == (late_arrival["rev"], saved.rev)
        replacement.refresh_from_db()
        assert replacement.pending_hides == {}
    else:
        saved = Media.objects.get(pk=photo.pk)
        assert (saved.is_private, saved.is_primary) == (True, False)
        assert saved.rev != original_rev
        change = pending.get()
        assert (change.base_rev, change.rev) == (original_rev, saved.rev)


def test_legacy_bare_id_pending_and_taken_hides_still_read(desktop: Path) -> None:
    story = make_fiction("Truyện cũ CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    original_rev = story.rev
    assert services.push(now=NOW) == 1
    # Row stored before the <entity>:<id> format uses a bare UUID string for an entry.
    wait = ReceivedBundle.objects.create(
        machine="laptop",
        sequence=1,
        received_at=NOW,
        pending_hides={str(story.pk): False},
        taken_hides={str(story.pk): False},
    )
    assert services.apply_received(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    with pytest.raises(vault.UnhideWaitsForHide):
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
        )
    # When the waiting bundle applies without carrying the entry, the taken hide becomes local.
    desktop.mkdir(parents=True, exist_ok=True)
    _peer_file(desktop, 1)
    assert services.apply_received(now=NOW) == 1
    wait.refresh_from_db()
    assert wait.pending_hides == {}
    assert wait.taken_hides == {}
    story.refresh_from_db()
    assert story.rev != original_rev
    assert story.sensitivity_override == Sensitivity.PRIVATE
    change = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).get()
    assert (change.base_rev, change.rev) == (original_rev, story.rev)
    assert not vault_selectors.list_entries(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
