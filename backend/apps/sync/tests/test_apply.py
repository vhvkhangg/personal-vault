"""Apply: the other machine's received bundles, in order, a bundle at a time, by the
rule table; a record changed on both sides waits as a conflict
(docs/modules/sync.md → Slice 4)."""

from __future__ import annotations

import gzip
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.apps import apps as django_apps
from django.db import connection

from apps.feed import selectors as feed_reads
from apps.feed import services as feed
from apps.feed.adapters import FetchAnswer
from apps.feed.models import Item as FeedItem
from apps.feed.tests.factories import FakeFetcher, rss, rss_item, source
from apps.fiction.tests.factories import T0, make_fiction
from apps.finance import selectors as finance_reads
from apps.finance import services as finance
from apps.finance.models import LedgerEntry, LedgerFlow
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import make_category, make_wallet
from apps.media import errors as media_errors
from apps.media import selectors as media_selectors
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.people import services as people
from apps.people.models import Person, PersonRole
from apps.people.tests.factories import make_person
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import (
    Conflict,
    ConflictClosed,
    ConflictKind,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
    Tombstone,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, forget, item, record_now, with_rev
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import change_token, make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


@pytest.mark.django_db
@pytest.mark.parametrize("exists", [False, True])
@pytest.mark.parametrize("here", [Sensitivity.PUBLIC, Sensitivity.PRIVATE, None])
@pytest.mark.parametrize("incoming_nsfw", [False, True])
def test_apply_hide_visibility_combinations(
    desktop: Path, exists: bool, here: Sensitivity | None, incoming_nsfw: bool
) -> None:
    story: Entry = (
        make_person("Người quen CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
        if here is None
        else make_fiction("Truyện CANARY-PRIVATE", override=here)
    )
    _, hide = _laptop_edit(story.pk, nsfw=incoming_nsfw, sensitivity_override=Sensitivity.PRIVATE)
    hide["base_rev"] = uuid4()
    if not exists:
        forget(story.pk)

    deliver(desktop, [hide])
    if exists and here is None and not incoming_nsfw:
        # Persist the hide at receipt even when the module default is already PRIVATE.
        assert Entry.objects.get(pk=story.pk).sensitivity_override == Sensitivity.PRIVATE
    assert services.apply_received(now=NOW) == 1

    if exists:
        updated = Entry.objects.get(pk=story.pk)
        assert updated.nsfw == incoming_nsfw
        if here is None and not incoming_nsfw:
            assert updated.sensitivity_override == Sensitivity.PRIVATE
        assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    else:
        assert not Entry.objects.filter(pk=story.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("hides", [(False, False), (False, True), (True, False), (True, True)])
def test_saved_hides_keep_the_most_restrictive_flag(
    desktop: Path, hides: tuple[bool, bool]
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    for sequence, nsfw in enumerate(hides, 1):
        ReceivedBundle.objects.create(
            machine="laptop", sequence=sequence, received_at=NOW,
            pending_hides={str(story.pk): nsfw},
        )  # fmt: skip

    assert services.apply_received(now=NOW) == 0

    assert Entry.objects.get(pk=story.pk).nsfw == any(hides)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
def test_a_rescan_can_only_add_or_strengthen_saved_hides(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    other = make_fiction("Truyện khác CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    _, hiding = _laptop_edit(story.pk, nsfw=False, sensitivity_override=Sensitivity.PRIVATE)
    deliver(desktop, [], [hiding])
    (desktop / "laptop-000001.age").unlink()
    saved = {str(story.pk): True, str(other.pk): False}
    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=2)
    ReceivedBundle.objects.filter(pk=waiting.pk).update(pending_hides=saved)

    services.apply_received(now=NOW)

    waiting.refresh_from_db()
    assert waiting.pending_hides == saved
    assert Entry.objects.get(pk=story.pk).nsfw
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=other.pk).exists()


@pytest.mark.django_db
def test_a_saved_hide_applies_to_a_record_created_by_a_peer_bundle(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    forget(story.pk)
    deliver(desktop, [item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=saved)], [])
    (desktop / "laptop-000002.age").unlink()
    ReceivedBundle.objects.filter(machine="laptop", sequence=2).update(
        pending_hides={str(story.pk): True}
    )

    assert services.apply_received(now=NOW) == 1

    assert Entry.objects.get(pk=story.pk).nsfw
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("pending_nsfw", [False, True])
def test_local_edit_cannot_unhide_while_a_verified_hide_waits(
    desktop: Path, pending_nsfw: bool
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    wait = ReceivedBundle.objects.create(
        machine="laptop", sequence=1, received_at=NOW, pending_hides={str(story.pk): pending_nsfw}
    )
    assert services.apply_received(now=NOW) == 0

    with pytest.raises(vault.UnhideWaitsForHide):
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
        )

    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=story.pk).nsfw == pending_nsfw
    ReceivedBundle.objects.filter(pk=wait.pk).update(applied_at=NOW, pending_hides={})
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW)
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_waiting_hide_applies_before_the_next_bundle_is_read(
    desktop: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    _, hiding = _laptop_edit(story.pk, nsfw=True)
    deliver(desktop, [], [hiding], [])
    (desktop / "laptop-000001.age").unlink()

    class ObserveVisibility(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            if name in {"laptop-000002.age", "laptop-000003.age"}:
                assert not connection.in_atomic_block
            if name == "laptop-000003.age":
                assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
            return super().read(name)

    monkeypatch.setattr(adapters, "sync_folder", lambda: ObserveVisibility(desktop))

    assert services.apply_received(now=NOW) == 0


@pytest.mark.django_db
@pytest.mark.parametrize("pending_nsfw", [False, True])
def test_saved_hide_survives_a_local_change_to_a_public_role(
    desktop: Path, pending_nsfw: bool
) -> None:
    person = make_person("Người quen CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    ReceivedBundle.objects.create(
        machine="laptop", sequence=1, received_at=NOW, pending_hides={str(person.pk): pending_nsfw}
    )
    assert services.apply_received(now=NOW) == 0

    people.update_person(person.pk, mode=PRIVATE, now=NOW, changes={"role": PersonRole.CREATOR})

    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=person.pk).exists()
    assert Entry.objects.get(pk=person.pk).nsfw == pending_nsfw


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


def _laptop_edit(entry_id: UUID, **entry_fields: Any) -> tuple[UUID, dict[str, Any]]:
    """An edit the laptop made to an entry both machines had: (its base, its item)."""
    record = record_now(ENTRY_ENTITY, entry_id)
    assert record is not None
    base = record["entry"]["rev"]
    record["entry"].update(entry_fields)
    rev = new_id()
    return base, item(ENTRY_ENTITY, entry_id, base=base, rev=rev, record=with_rev(record, rev))


def _open_conflict(entry_id: UUID) -> Conflict:
    return Conflict.objects.get(entity_id=entry_id, closed_at__isnull=True)


def _applied() -> list[int]:
    rows = ReceivedBundle.objects.filter(applied_at__isnull=False).order_by("sequence")
    return list(rows.values_list("sequence", flat=True))


# --- the rule table ---------------------------------------------------------------


@pytest.mark.django_db
def test_fetch_after_a_synced_source_move_keeps_validators_with_the_old_address(
    desktop: Path,
) -> None:
    original = source(
        url="https://before.test/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE", nsfw=True
    )
    prior = FakeFetcher(
        {
            original.url: FetchAnswer(200, rss(rss_item("old")), '"CANARY-PRIVATE"', "old date"),
        }
    )
    feed.fetch_sources([original.pk], mode=PRIVATE, now=NOW, fetcher=prior)
    saved = record_now(ENTRY_ENTITY, original.pk)
    assert saved is not None
    assert {"feed.item", "feed.fetchstate"}.isdisjoint(saved["children"])
    address = "https://after.test/CANARY-PRIVATE"
    saved["module"]["row"]["url"] = address
    rev = new_id()
    deliver(
        desktop,
        [item(ENTRY_ENTITY, original.pk, base=original.rev, rev=rev, record=with_rev(saved, rev))],
    )
    assert services.apply_received(now=NOW) == 1
    assert feed_reads.get_source(original.pk, mode=PRIVATE).url == address
    old_item = FeedItem.objects.get(source=original, key="old")
    assert list(feed_reads.list_items(mode=PRIVATE)) == []
    assert list(feed_reads.search_items(FeedItem.objects.all(), "Bài thử", mode=PRIVATE)) == []
    assert feed_reads.get_source(original.pk, mode=PRIVATE).item_count == 0
    with pytest.raises(feed.ItemNotFound):
        feed.save_items([old_item.pk], mode=PRIVATE, now=NOW)
    next_fetch = FakeFetcher({address: FetchAnswer(503)})
    for offset in (1, 2):
        feed.fetch_sources(
            [original.pk], mode=PRIVATE, now=NOW + timedelta(seconds=offset), fetcher=next_fetch
        )
    assert next_fetch.calls == [(address, "", ""), (address, "", "")]
    assert not FeedItem.objects.filter(source=original).exists()


@pytest.mark.django_db
def test_a_new_record_is_written_as_the_laptop_has_it(desktop: Path) -> None:
    story = make_fiction("Truyện mới")
    record = record_now(ENTRY_ENTITY, story.pk)
    forget(story.pk)  # this machine never had it
    deliver(desktop, [item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=record)])
    changes_before = SyncChange.objects.count()
    assert services.apply_received(now=NOW) == 1
    assert record_now(ENTRY_ENTITY, story.pk) == record
    assert SyncChange.objects.count() == changes_before  # applying records no change
    found = vault_selectors.search_global("Truyện mới", mode=PRIVATE, tag_ids=())
    assert story.pk in [e.pk for group in found.groups for e in group.items]


@pytest.mark.django_db
def test_a_record_already_here_is_skipped(desktop: Path) -> None:
    story = make_fiction()
    record = record_now(ENTRY_ENTITY, story.pk)
    deliver(desktop, [item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=record)])
    assert services.apply_received(now=NOW) == 1
    assert _applied() == [1]
    assert not Conflict.objects.exists()


@pytest.mark.django_db
def test_an_edit_on_the_agreed_version_is_applied(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    story.refresh_from_db()
    assert (story.rating, story.rev) == (5, edit["rev"])


@pytest.mark.django_db
def test_a_column_the_older_sender_lacks_keeps_this_machines_value(desktop: Path) -> None:
    story = make_fiction()
    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=T0)
    _, edit = _laptop_edit(story.pk, favorite=True)
    del edit["record"]["entry"]["rating"]  # the laptop's app has no such column yet
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    story.refresh_from_db()
    assert (story.favorite, story.rating) == (True, 3)


@pytest.mark.django_db
def test_both_edited_waits_as_a_conflict_and_keeps_this_machines_version(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)  # edited here too
    story.refresh_from_db()
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    assert Entry.objects.get(pk=story.pk).rating == 2
    conflict = _open_conflict(story.pk)
    assert (conflict.kind, conflict.local_rev) == (ConflictKind.BOTH_EDITED, story.rev)
    assert conflict.incoming_item()["rev"] == str(edit["rev"])
    assert (conflict.machine, conflict.sequence) == ("laptop", 1)
    assert _applied() == [1]  # the bundle is done; the conflict waits on its own


@pytest.mark.django_db
def test_a_peer_upsert_that_is_an_ancestor_of_the_local_rev_is_stale(desktop: Path) -> None:
    story = make_fiction("Truyện cũ hơn bản cục bộ CANARY-PRIVATE")
    r1 = story.rev
    record_r1 = record_now(ENTRY_ENTITY, story.pk)
    assert record_r1 is not None
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=T0)
    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=T0)
    story.refresh_from_db()
    r3 = story.rev
    changes_before = SyncChange.objects.count()

    deliver(desktop, [item(ENTRY_ENTITY, story.pk, base=None, rev=r1, record=record_r1)])
    assert services.apply_received(now=NOW) == 1

    here = Entry.objects.get(pk=story.pk)
    assert (here.rating, here.rev) == (5, r3)
    assert not Conflict.objects.exists()
    assert SyncChange.objects.count() == changes_before
    assert _applied() == [1]


@pytest.mark.django_db
@pytest.mark.parametrize("how", ["private", "nsfw"])
def test_a_peer_ancestor_upsert_carrying_a_hide_is_a_conflict(desktop: Path, how: str) -> None:
    story = make_fiction(
        "Truyện cũ mang ẩn CANARY-PRIVATE",
        override=Sensitivity.PRIVATE if how == "private" else Sensitivity.PUBLIC,
        nsfw=how == "nsfw",
    )
    r1 = story.rev
    record_r1 = record_now(ENTRY_ENTITY, story.pk)
    assert record_r1 is not None

    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=T0)
    story.refresh_from_db()
    r2 = story.rev
    assert story.pk in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]

    deliver(desktop, [item(ENTRY_ENTITY, story.pk, base=None, rev=r1, record=record_r1)])
    assert services.apply_received(now=NOW) == 1

    conflict = _open_conflict(story.pk)
    assert (conflict.kind, conflict.local_rev) == (ConflictKind.BOTH_EDITED, r2)
    assert conflict.incoming_item()["rev"] == str(r1)
    assert story.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]
    here = Entry.objects.get(pk=story.pk)
    assert here.rev == r2
    assert here.nsfw is (how == "nsfw")
    if how == "private":
        assert here.sensitivity_override == Sensitivity.PRIVATE
    assert _applied() == [1]


@pytest.mark.django_db
@pytest.mark.parametrize("hide", [{"sensitivity_override": Sensitivity.PRIVATE}, {"nsfw": True}])
def test_a_hide_from_the_other_machine_wins_at_once_in_a_conflict(
    desktop: Path, hide: dict[str, Any]
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    _, edit = _laptop_edit(story.pk, rating=5, **hide)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    story.refresh_from_db()
    changes_before = SyncChange.objects.count()
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    assert story.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]
    here = Entry.objects.get(pk=story.pk)
    assert (here.rating, here.rev) == (2, story.rev)  # the rest still waits
    assert _open_conflict(story.pk).kind == ConflictKind.BOTH_EDITED
    assert SyncChange.objects.count() == changes_before


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("override", "role_there"),
    [(None, PersonRole.ACQUAINTANCE), (Sensitivity.PUBLIC, PersonRole.ME)],
)
def test_a_person_hidden_by_a_role_change_there_is_hidden_here(
    desktop: Path, override: Sensitivity | None, role_there: PersonRole
) -> None:
    """A person's visibility follows its role (in the module row), not only the entry row:
    the other machine's version is judged on its own rows."""
    person = make_person("Người CANARY-PRIVATE", role=PersonRole.CREATOR, override=override)
    record = record_now(ENTRY_ENTITY, person.pk) or {}
    base, rev = record["entry"]["rev"], new_id()
    record["module"]["row"]["role"] = role_there
    edit = item(ENTRY_ENTITY, person.pk, base=base, rev=rev, record=with_rev(record, rev))
    vault.set_rating(person.pk, mode=PRIVATE, rating=2, now=T0)  # edited here too
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    assert _open_conflict(person.pk).kind == ConflictKind.BOTH_EDITED
    assert person.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]
    assert Person.objects.get(pk=person.pk).role == PersonRole.CREATOR  # the rest waits


@pytest.mark.django_db
def test_a_conflict_without_a_hide_changes_nothing_here(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5, sensitivity_override=Sensitivity.PUBLIC)
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PRIVATE, nsfw=False, now=T0)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    here = Entry.objects.get(pk=story.pk)
    assert here.sensitivity_override == Sensitivity.PRIVATE  # never un-hidden by a conflict
    assert story.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]


@pytest.mark.django_db
def test_a_later_edit_of_a_conflicted_record_updates_the_conflict(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    first_history, later_history = new_id(), new_id()
    edit["earlier_revs"] = [first_history]
    later = dict(edit, base_rev=edit["rev"], rev=new_id(), earlier_revs=[later_history])
    later["record"] = with_rev(record_now(ENTRY_ENTITY, story.pk) or {}, later["rev"])
    deliver(desktop, [edit], [later])
    services.apply_received(now=NOW)
    assert Conflict.objects.filter(entity_id=story.pk).count() == 1
    held = _open_conflict(story.pk).incoming_item()
    assert held["rev"] == str(later["rev"])
    assert held["earlier_revs"] == sorted(map(str, (first_history, later_history, edit["rev"])))


@pytest.mark.django_db
def test_a_change_made_on_this_machines_version_closes_the_conflict(desktop: Path) -> None:
    """The laptop resolved it: its new version is based on this machine's rev."""
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    _, resolved = _laptop_edit(story.pk, rating=4)  # based on this machine's rev now
    deliver(desktop, [resolved])
    services.apply_received(now=NOW)
    assert Entry.objects.get(pk=story.pk).rating == 4
    conflict = Conflict.objects.get(entity_id=story.pk)
    assert conflict.closed_how == ConflictClosed.RESOLVED_THERE
    assert conflict.closed_at == NOW


@pytest.mark.django_db
def test_a_delete_on_the_agreed_version_is_applied_and_remembered(desktop: Path) -> None:
    story = make_fiction()
    gone = item(ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert Tombstone.objects.get(entity_id=story.pk).rev == gone["rev"]


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["upsert", "tombstone", "never here", "unrelated"])
def test_resend_uses_revision_history(desktop: Path, state: str) -> None:
    story = make_fiction()
    _, resent = _laptop_edit(story.pk, rating=4)
    resent.update(base_rev=None, earlier_revs=[story.rev, new_id()])
    if state == "tombstone":
        resent.update(record=None, operation="tombstone", took=[])
    elif state == "never here":
        forget(story.pk)
    elif state == "unrelated":
        vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    deliver(desktop, [resent])
    assert services.apply_received(now=NOW) == 1
    if state == "unrelated":
        assert _open_conflict(story.pk).kind == ConflictKind.BOTH_EDITED
        assert Entry.objects.get(pk=story.pk).rating == 2
        return
    assert not Conflict.objects.exists()
    if state == "tombstone":
        assert Tombstone.objects.get(entity_id=story.pk).rev == resent["rev"]
    else:
        assert Entry.objects.get(pk=story.pk).rating == 4
    applied = django_apps.get_model("sync", "AppliedChange").objects.get(entity_id=story.pk)
    assert (applied.machine, applied.sequence, applied.entity) == ("laptop", 1, ENTRY_ENTITY)
    assert set(applied.revs) == set(map(str, [resent["rev"], *resent["earlier_revs"]]))


@pytest.mark.django_db
def test_held_peer_edit_retries_at_a_revision_in_its_history(desktop: Path) -> None:
    story = make_fiction()
    intermediate, final = new_id(), new_id()
    _, resent = _laptop_edit(story.pk, rating=5)
    resent.update(
        base_rev=None, rev=final, record=with_rev(resent["record"], final),
        earlier_revs=[intermediate],
    )  # fmt: skip
    deliver(desktop, [resent])
    services.apply_received(now=NOW)
    _open_conflict(story.pk)
    # The prerequisite may come from another stream (e.g. own replay after restore).
    # Install that revision without letting it replace the held slot.
    Entry.objects.filter(pk=story.pk).update(rev=intermediate)
    services.apply_received(now=NOW)
    assert Entry.objects.get(pk=story.pk).rev == final
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    applied = django_apps.get_model("sync", "AppliedChange").objects.get(entity_id=story.pk)
    assert set(applied.revs) == {str(intermediate), str(final)}


@pytest.mark.django_db
@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
def test_a_refused_item_does_not_drop_a_valid_items_hide(desktop: Path, nsfw: bool) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    override = Sensitivity.PUBLIC if nsfw else Sensitivity.PRIVATE
    _, hide = _laptop_edit(story.pk, nsfw=nsfw, sensitivity_override=override)
    deliver(desktop, [hide, {}])
    assert ReceivedBundle.objects.get(machine="laptop").pending_hides == {str(story.pk): nsfw}
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert services.apply_received(now=NOW) == 0


@pytest.mark.django_db
@pytest.mark.parametrize("created_at", ["bad timestamp", "2026-12-01T00:00:00"])
@pytest.mark.parametrize("nsfw", [True, False], ids=["nsfw", "private-override"])
def test_a_bad_bundle_timestamp_does_not_drop_a_valid_hide(
    desktop: Path, created_at: str, nsfw: bool
) -> None:
    story = make_fiction("CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    override = Sensitivity.PUBLIC if nsfw else Sensitivity.PRIVATE
    _, hide = _laptop_edit(story.pk, nsfw=nsfw, sensitivity_override=override)
    payload = {
        "format": bundle.FORMAT, "version": bundle.VERSION, "machine": "laptop", "sequence": 1,
        "created_at": created_at, "schema": bundle.local_schema(), "changes": [hide],
        "gives_up": None, "asks": {},
    }  # fmt: skip
    sealed = adapters.seal(
        gzip.compress(json.dumps(payload, default=bundle.encode).encode()), SECRET
    )
    desktop.mkdir(parents=True)
    (desktop / bundle.bundle_file_name("laptop", 1)).write_bytes(sealed)

    assert services.pull(now=NOW) == 1
    assert ReceivedBundle.objects.get(machine="laptop").pending_hides == {str(story.pk): nsfw}
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert services.apply_received(now=NOW) == 0
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY


@pytest.mark.django_db
def test_a_record_restored_after_its_delete_comes_back(desktop: Path) -> None:
    story = make_fiction()
    record = record_now(ENTRY_ENTITY, story.pk) or {}
    tombstone_rev = new_id()
    gone = item(ENTRY_ENTITY, story.pk, base=story.rev, rev=tombstone_rev, record=None,
                operation="tombstone")  # fmt: skip
    back_rev = new_id()
    back = item(ENTRY_ENTITY, story.pk, base=tombstone_rev, rev=back_rev,
                record=with_rev(record, back_rev))  # fmt: skip
    deliver(desktop, [gone], [back])
    services.apply_received(now=NOW)
    assert Entry.objects.get(pk=story.pk).rev == back_rev
    assert not Tombstone.objects.filter(entity_id=story.pk).exists()
    assert not Conflict.objects.exists()


@pytest.mark.django_db
def test_a_delete_of_a_record_never_here_is_skipped(desktop: Path) -> None:
    gone = item(ENTRY_ENTITY, uuid4(), base=new_id(), rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip
    deliver(desktop, [gone])
    assert services.apply_received(now=NOW) == 1
    assert not Conflict.objects.exists()


@pytest.mark.django_db
def test_a_peer_delete_of_an_unsent_created_record_never_here_is_skipped(desktop: Path) -> None:
    story_id = uuid4()
    gone = item(
        ENTRY_ENTITY,
        story_id,
        base=None,
        rev=new_id(),
        record=None,
        operation="tombstone",
        earlier=(new_id(), new_id()),
    )
    changes_before = SyncChange.objects.count()
    deliver(desktop, [gone])
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=story_id).exists()
    assert not Tombstone.objects.filter(entity_id=story_id).exists()
    assert not Conflict.objects.exists()
    assert (
        not django_apps.get_model("sync", "AppliedChange")
        .objects.filter(entity_id=story_id)
        .exists()
    )
    assert SyncChange.objects.count() == changes_before


@pytest.mark.django_db
def test_deleted_there_but_edited_here_is_a_conflict(desktop: Path) -> None:
    story = make_fiction()
    base = story.rev
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    gone = item(ENTRY_ENTITY, story.pk, base=base, rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    assert Entry.objects.filter(pk=story.pk).exists()
    assert _open_conflict(story.pk).kind == ConflictKind.DELETED_THERE


@pytest.mark.django_db
def test_deleted_here_but_edited_there_is_a_conflict(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert _open_conflict(story.pk).kind == ConflictKind.DELETED_HERE


@pytest.mark.django_db
def test_an_edit_of_a_record_never_here_is_a_conflict(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    forget(story.pk)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert _open_conflict(story.pk).kind == ConflictKind.NEVER_HERE


@pytest.mark.django_db
def test_a_sensitivity_change_applies_and_hides_the_record_in_public_mode(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    _, edit = _laptop_edit(story.pk, sensitivity_override=Sensitivity.PRIVATE)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    assert story.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]
    assert story.pk in [e.pk for e in vault_selectors.list_entries(mode=PRIVATE)]


# --- order and units --------------------------------------------------------------


@pytest.mark.django_db
def test_bundles_apply_in_order_and_once(desktop: Path) -> None:
    story = make_fiction()
    _, first = _laptop_edit(story.pk, rating=3)
    second_rev = new_id()
    record = record_now(ENTRY_ENTITY, story.pk) or {}
    record["entry"]["rating"] = 4
    second = item(ENTRY_ENTITY, story.pk, base=first["rev"], rev=second_rev,
                  record=with_rev(record, second_rev))  # fmt: skip
    deliver(desktop, [first], [second])
    assert services.apply_received(now=NOW) == 2
    assert Entry.objects.get(pk=story.pk).rating == 4
    assert services.apply_received(now=NOW) == 0  # a duplicate run applies nothing
    assert _applied() == [1, 2]
    assert not Conflict.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "spoil",
    [
        lambda i: i.pop("earlier_revs"),
        lambda i: i.update(earlier_revs=["not-a-rev"]),
        lambda i: i.update(earlier_revs=str(new_id())),
        lambda i: i.update(entity="vault.nothing"),
        lambda i: i["record"]["entry"].update(colour="red"),  # a column this app lacks
        lambda i: i["record"]["entry"].update(rating="năm"),  # not a number
        lambda i: i["record"]["entry"].update(kind="x" * 300),  # too long
        lambda i: i["record"]["entry"].update(id=str(uuid4())),  # another record's id
        lambda i: i["record"]["children"].update(
            {
                "vault.entryname": [
                    dict(i["record"]["children"]["vault.entryname"][0], entry_id=str(uuid4()))
                ]
            }
        ),  # a child of another entry
    ],
)
def test_a_bundle_this_app_refuses_applies_nothing_and_stops(desktop: Path, spoil: Any) -> None:
    story, other = make_fiction("Một"), make_fiction("Hai")
    _, good = _laptop_edit(other.pk, rating=5)
    _, bad = _laptop_edit(story.pk, rating=4)
    spoil(bad)
    deliver(desktop, [good, bad], [])
    assert services.apply_received(now=NOW) == 0
    assert Entry.objects.get(pk=other.pk).rating is None  # not half applied
    problem = SyncProblem.objects.get(machine="laptop")
    assert (problem.kind, problem.sequence) == (ProblemKind.CANNOT_APPLY, 1)
    assert _applied() == []  # bundle 2 waits


@pytest.mark.django_db
def test_a_bundle_whose_file_is_gone_stops_that_machine(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    deliver(desktop, [edit])
    (desktop / "laptop-000001.age").unlink()
    assert services.apply_received(now=NOW) == 0
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY


# --- held back --------------------------------------------------------------------


@pytest.mark.django_db
def test_a_tag_with_a_name_taken_here_waits_and_the_rest_applies(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    theirs = Tag(id=uuid4(), group=group, name=mine.name, normalized=mine.normalized, rev=new_id())
    row = {f.attname: getattr(theirs, f.attname) for f in Tag._meta.local_concrete_fields}
    tag_record = {"model": "vault.tag", "row": row}
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    deliver(desktop, [item("vault.tag", theirs.pk, base=None, rev=theirs.rev,
                           record=tag_record), edit])  # fmt: skip
    services.apply_received(now=NOW)
    assert _open_conflict(theirs.pk).kind == ConflictKind.CLASH
    assert Entry.objects.get(pk=story.pk).rating == 5
    assert Tag.objects.filter(group=group).count() == 1


@pytest.mark.django_db
def test_a_tag_held_for_a_clash_applies_once_the_name_is_free(desktop: Path) -> None:
    """Slice 5: retried by itself, like a missing link."""
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    theirs = Tag(id=uuid4(), group=group, name=mine.name, normalized=mine.normalized, rev=new_id())
    row = {f.attname: getattr(theirs, f.attname) for f in Tag._meta.local_concrete_fields}
    deliver(desktop, [item("vault.tag", theirs.pk, base=None, rev=theirs.rev,
                           record={"model": "vault.tag", "row": row})])  # fmt: skip
    services.apply_received(now=NOW)
    assert _open_conflict(theirs.pk).kind == ConflictKind.CLASH
    services.apply_received(now=NOW)  # still taken: still waiting
    assert _open_conflict(theirs.pk).kind == ConflictKind.CLASH
    vault.rename_tag(mine.pk, mode=PRIVATE, name="Khác")
    services.apply_received(now=NOW)
    assert Tag.objects.get(pk=theirs.pk).rev == theirs.rev
    conflict = Conflict.objects.get(entity_id=theirs.pk)
    assert conflict.closed_how == ConflictClosed.APPLIED_AFTER_CLASH


@pytest.mark.django_db
def test_a_clash_resolved_on_the_laptop_closes_as_resolved_there(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    theirs = Tag(id=uuid4(), group=group, name=mine.name, normalized=mine.normalized, rev=new_id())
    row = {f.attname: getattr(theirs, f.attname) for f in Tag._meta.local_concrete_fields}
    renamed_rev = new_id()
    renamed = dict(row, name="Khác", normalized="khac", rev=renamed_rev)
    deliver(desktop,
            [item("vault.tag", theirs.pk, base=None, rev=theirs.rev,
                  record={"model": "vault.tag", "row": row})],
            [item("vault.tag", theirs.pk, base=theirs.rev, rev=renamed_rev,
                  record={"model": "vault.tag", "row": renamed})])  # fmt: skip
    services.apply_received(now=NOW)
    conflict = Conflict.objects.get(entity_id=theirs.pk)
    assert conflict.closed_how == ConflictClosed.RESOLVED_THERE  # a newer version, not a retry


@pytest.mark.django_db
def test_a_name_freed_later_in_the_same_bundle_is_no_clash(desktop: Path) -> None:
    """On the laptop: a new tag "Cũ" after renaming the old "Cũ" to "Cũ Hai". The new
    tag comes first in the bundle, while the old one is still "Cũ" here."""
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    old = vault.create_tag(group.pk, mode=PRIVATE, name="Cũ")
    renamed = record_now("vault.tag", old.pk) or {}
    renamed["row"].update(name="Cũ Hai", normalized="cu hai")
    rename_rev = new_id()
    new_tag = Tag(id=uuid4(), group=group, name=old.name, normalized=old.normalized,
                  rev=new_id())  # fmt: skip
    row = {f.attname: getattr(new_tag, f.attname) for f in Tag._meta.local_concrete_fields}
    deliver(desktop, [
        item("vault.tag", new_tag.pk, base=None, rev=new_tag.rev,
             record={"model": "vault.tag", "row": row}),
        item("vault.tag", old.pk, base=old.rev, rev=rename_rev,
             record=with_rev(renamed, rename_rev)),
    ])  # fmt: skip
    services.apply_received(now=NOW)
    assert not Conflict.objects.exists()
    assert sorted(Tag.objects.filter(group=group).values_list("name", flat=True)) == [
        "Cũ", "Cũ Hai"]  # fmt: skip


@pytest.mark.django_db
def test_a_record_pointing_at_a_missing_one_waits_until_it_arrives(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    story = make_fiction()
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    tag_item = item("vault.tag", tag.pk, base=None, rev=tag.rev,
                    record=record_now("vault.tag", tag.pk))  # fmt: skip
    story_item = item(ENTRY_ENTITY, story.pk, base=None, rev=Entry.objects.get(pk=story.pk).rev,
                      record=record_now(ENTRY_ENTITY, story.pk))  # fmt: skip
    forget(story.pk)
    Tag.objects.filter(pk=tag.pk).delete()
    SyncChange.objects.filter(entity_id=tag.pk).delete()
    deliver(desktop, [story_item])  # the tag has not come yet
    services.apply_received(now=NOW)
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert _open_conflict(story.pk).kind == ConflictKind.MISSING_LINK
    services.apply_received(now=NOW + timedelta(minutes=1))
    assert _open_conflict(story.pk).detected_at == NOW
    deliver(desktop, [tag_item])
    services.apply_received(now=NOW)
    assert Entry.objects.filter(pk=story.pk).exists()  # tried again, now whole
    assert Conflict.objects.get(entity_id=story.pk).closed_how == ConflictClosed.APPLIED


@pytest.mark.django_db
def test_links_inside_one_bundle_apply_in_any_order(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    story = make_fiction()
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    tag_item = item("vault.tag", tag.pk, base=None, rev=tag.rev,
                    record=record_now("vault.tag", tag.pk))  # fmt: skip
    story_item = item(ENTRY_ENTITY, story.pk, base=None, rev=Entry.objects.get(pk=story.pk).rev,
                      record=record_now(ENTRY_ENTITY, story.pk))  # fmt: skip
    forget(story.pk)
    Tag.objects.filter(pk=tag.pk).delete()
    deliver(desktop, [story_item, tag_item])  # the entry first, its tag after
    services.apply_received(now=NOW)
    assert Entry.objects.filter(pk=story.pk).exists()
    assert not Conflict.objects.exists()


# --- sync_now and status -----------------------------------------------------------


@pytest.mark.django_db
def test_sync_now_applies_what_it_receives(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    deliver(desktop, [edit])
    result = services.sync_now(now=NOW)
    assert result.applied == 1
    assert Entry.objects.get(pk=story.pk).rating == 5


@pytest.mark.django_db
def test_peer_ledger_applies_and_used_category_tombstone_is_held(desktop: Path) -> None:
    wallet, category = make_wallet(), make_category()
    entry = finance.create_ledger_entry(
        mode=PRIVATE, now=FINANCE_NOW, flow=LedgerFlow.EXPENSE, wallet_id=wallet.pk,
        category_id=category.pk, amount="45000", note="Chi thử CANARY-PRIVATE",
    )  # fmt: skip
    label = "finance.ledgerentry"
    incoming = item(label, entry.pk, base=None, rev=entry.rev, record=record_now(label, entry.pk))
    LedgerEntry.objects.filter(pk=entry.pk).delete()
    SyncChange.objects.filter(entity_id=entry.pk).delete()
    deliver(desktop, [incoming])
    assert services.apply_received(now=NOW) == 1
    saved = finance_reads.get_ledger_entry(entry.pk, mode=PRIVATE)
    assert (saved.amount, saved.rev, saved.note) == (45000, entry.rev, entry.note)
    assert finance_reads.get_wallet(wallet.pk, mode=PRIVATE).balance == 1455000
    assert not SyncChange.objects.filter(entity_id=entry.pk).exists()

    gone = item("finance.category", category.pk, base=category.rev, rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip
    deliver(desktop, [gone])
    services.apply_received(now=NOW)
    conflict = _open_conflict(category.pk)
    assert conflict.entity == "finance.category"
    assert finance_reads.get_category(category.pk, mode=PRIVATE) == category
    assert finance_reads.get_ledger_entry(entry.pk, mode=PRIVATE) == saved


# --- image hides on conflict, clash, missing link and waiting bundles (A2) ------------

MEDIA_ENTITY = "media.media"


def _laptop_media_hide(media_id: UUID, *, base: UUID | None = None) -> dict[str, Any]:
    record = record_now(MEDIA_ENTITY, media_id)
    assert record is not None
    actual_base = record["row"]["rev"] if base is None else base
    record["row"]["is_private"] = True
    record["row"]["is_primary"] = False
    rev = new_id()
    return item(MEDIA_ENTITY, media_id, base=actual_base, rev=rev, record=with_rev(record, rev))


def _assert_media_visible_in_public(client: Any, entry_id: UUID, media_id: UUID) -> None:
    assert client.get(f"/api/media/{media_id}/file").status_code == 200
    assert client.get(f"/api/media/{media_id}/small").status_code == 200
    listed = client.get(f"/api/media?entry={entry_id}").json()
    assert str(media_id) in [row["id"] for row in listed]


def _assert_media_hidden_in_public(client: Any, entry_id: UUID, media_id: UUID) -> None:
    assert client.get(f"/api/media/{media_id}/file").status_code == 404
    assert client.get(f"/api/media/{media_id}/small").status_code == 404
    listed = client.get(f"/api/media?entry={entry_id}").json()
    assert str(media_id) not in [row["id"] for row in listed]


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["both_edited", "clash", "missing_link"])
@pytest.mark.parametrize("was_main", [True, False])
def test_image_hide_applies_on_receipt_of_conflict_clash_and_missing_link(
    desktop: Path, kind: str, was_main: bool
) -> None:
    public_client = make_owner_client()
    story = make_fiction("Truyện có ảnh CANARY-PRIVATE")
    [first, second] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture()), upload(data=picture_bytes(color="blue"))],
        private=False,
    )
    target = first if was_main else second
    other = second if was_main else first
    hide = _laptop_media_hide(target.pk)
    if kind == "both_edited":
        media_services.set_primary(target.pk, mode=PRIVATE, primary=not was_main)
        if was_main:
            media_services.set_primary(target.pk, mode=PRIVATE, primary=True)
    elif kind == "clash":
        hide["record"]["row"]["sha256"] = other.sha256
    else:
        hide["record"]["row"]["entry_id"] = str(new_id())
    target.refresh_from_db()
    rev_before = target.rev
    changes_before = SyncChange.objects.count()
    _assert_media_visible_in_public(public_client, story.pk, target.pk)

    deliver(desktop, [hide])
    # Already hidden on receipt, even before apply_received runs.
    target.refresh_from_db()
    assert (target.is_private, target.is_primary, target.rev) == (True, False, rev_before)
    _assert_media_hidden_in_public(public_client, story.pk, target.pk)

    assert services.apply_received(now=NOW) == 1
    target.refresh_from_db()
    assert (target.is_private, target.is_primary, target.rev) == (True, False, rev_before)
    expected_kind = {
        "both_edited": ConflictKind.BOTH_EDITED,
        "clash": ConflictKind.CLASH,
        "missing_link": ConflictKind.MISSING_LINK,
    }[kind]
    assert _open_conflict(target.pk).kind == expected_kind
    assert SyncChange.objects.count() == changes_before
    _assert_media_hidden_in_public(public_client, story.pk, target.pk)


@pytest.mark.django_db
def test_waiting_bundle_image_hide_refuses_unhide_until_applied(desktop: Path) -> None:
    client = make_owner_client()
    story = make_fiction("Truyện có ảnh chờ ẩn CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    assert photo.is_primary
    assert not photo.is_private
    hide = _laptop_media_hide(photo.pk)
    rev_before = photo.rev
    _assert_media_visible_in_public(client, story.pk, photo.pk)

    # Bundle 1 cannot apply; bundle 2 hides the image.
    deliver(desktop, [{}], [hide])
    assert services.apply_received(now=NOW) == 0
    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=2)
    assert waiting.pending_hides == {f"{MEDIA_ENTITY}:{photo.pk}": False}
    photo.refresh_from_db()
    assert (photo.is_private, photo.is_primary, photo.rev) == (True, False, rev_before)
    _assert_media_hidden_in_public(client, story.pk, photo.pk)

    # Un-hiding is refused via service and admin while bundle 2 waits.
    changes_before = SyncChange.objects.count()
    with pytest.raises(media_errors.MediaUnhideWaitsForHide):
        media_services.set_private(photo.pk, mode=PRIVATE, private=False)
    unlock(client)
    url = f"/admin/media/media/{photo.pk}/change/"
    admin_reply = client.post(url, {**change_token(client, url)}, follow=True)
    assert media_errors.MediaUnhideWaitsForHide.public_message in admin_reply.content.decode()
    photo.refresh_from_db()
    assert (photo.is_private, photo.is_primary, photo.rev) == (True, False, rev_before)
    assert SyncChange.objects.count() == changes_before

    # Once bundle 1 is repaired and both apply, un-hiding is allowed.
    repaired = bundle.make_bundle([], machine="laptop", sequence=1, now=NOW, secret=SECRET)
    (desktop / bundle.bundle_file_name("laptop", 1)).write_bytes(repaired)
    assert services.apply_received(now=NOW) == 2
    waiting.refresh_from_db()
    assert waiting.applied_at == NOW
    assert waiting.pending_hides == {}
    shown = media_services.set_private(photo.pk, mode=PRIVATE, private=False)
    assert not shown.is_private


# --- a received delete conflict hides what was edited here (C5) -----------------------


def _resolve_seen(conflict: Conflict) -> services.Seen:
    detail = selectors.conflict_detail(conflict.id, mode=PRIVATE)
    assert detail is not None
    return services.Seen(
        here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest
    )


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
def test_received_delete_conflict_hides_entry_at_once_and_resolves(
    desktop: Path, choice: str
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE xóa bên kia")
    base = story.rev
    # Laptop hid, trashed and purged before pushing: desktop receives only the tombstone.
    gone = item(ENTRY_ENTITY, story.pk, base=base, rev=new_id(), record=None, operation="tombstone")
    # Desktop edited the public entry locally.
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=T0)
    story.refresh_from_db()
    edited_rev = story.rev
    changes_before = SyncChange.objects.count()

    deliver(desktop, [gone])
    assert services.apply_received(now=NOW) == 1

    story.refresh_from_db()
    assert story.rev == edited_rev
    assert story.sensitivity_override == Sensitivity.PRIVATE
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    conflict = _open_conflict(story.pk)
    assert conflict.kind == ConflictKind.DELETED_THERE
    assert SyncChange.objects.count() == changes_before

    if choice == "keep":
        services.keep_here(conflict.id, mode=PRIVATE, seen=_resolve_seen(conflict), now=NOW)
        assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
        sent_seq = services.push(now=NOW)
        assert sent_seq is not None
        opened = bundle.read_bundle(
            (desktop / bundle.bundle_file_name("desktop", sent_seq)).read_bytes(), secret=SECRET
        )
        [sent] = [c for c in opened.changes if c["id"] == str(story.pk)]
        assert sent["record"]["entry"]["sensitivity_override"] == Sensitivity.PRIVATE
    else:
        services.take_there(conflict.id, mode=PRIVATE, seen=_resolve_seen(conflict), now=NOW)
        assert not Entry.objects.filter(pk=story.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
def test_received_delete_conflict_hides_image_at_once_and_resolves(
    desktop: Path, choice: str
) -> None:
    public_client = make_owner_client()
    story = make_fiction("Truyện có ảnh xóa bên kia CANARY-PRIVATE")
    [first, photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=private_picture(color="green"))],
        private=False,
    )
    base = photo.rev
    gone = item(MEDIA_ENTITY, photo.pk, base=base, rev=new_id(), record=None, operation="tombstone")
    # Desktop makes photo the main image locally.
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=True)
    photo.refresh_from_db()
    edited_rev = photo.rev
    changes_before = SyncChange.objects.count()
    _assert_media_visible_in_public(public_client, story.pk, photo.pk)

    deliver(desktop, [gone])
    assert services.apply_received(now=NOW) == 1

    photo.refresh_from_db()
    assert (photo.is_private, photo.is_primary, photo.rev) == (True, False, edited_rev)
    _assert_media_hidden_in_public(public_client, story.pk, photo.pk)
    conflict = _open_conflict(photo.pk)
    assert conflict.kind == ConflictKind.DELETED_THERE
    assert SyncChange.objects.count() == changes_before

    if choice == "keep":
        services.keep_here(conflict.id, mode=PRIVATE, seen=_resolve_seen(conflict), now=NOW)
        photo.refresh_from_db()
        assert (photo.is_private, photo.is_primary) == (True, False)
        _assert_media_hidden_in_public(public_client, story.pk, photo.pk)
        sent_seq = services.push(now=NOW)
        assert sent_seq is not None
        opened = bundle.read_bundle(
            (desktop / bundle.bundle_file_name("desktop", sent_seq)).read_bytes(), secret=SECRET
        )
        [sent] = [c for c in opened.changes if c["id"] == str(photo.pk)]
        assert (sent["record"]["row"]["is_private"], sent["record"]["row"]["is_primary"]) == (
            True,
            False,
        )
    else:
        services.take_there(conflict.id, mode=PRIVATE, seen=_resolve_seen(conflict), now=NOW)
        assert not Media.objects.filter(pk=photo.pk).exists()
    first.refresh_from_db()
    assert not first.is_private


@pytest.mark.django_db
def test_received_delete_conflict_leaves_other_record_types_untouched(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag gốc")
    tag_base = tag.rev
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag sửa")
    tag.refresh_from_db()

    wallet, category = make_wallet(), make_category()
    ledger = finance.create_ledger_entry(
        mode=PRIVATE,
        now=FINANCE_NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount="10000",
        note="Ghi chú gốc",
    )
    ledger_base = ledger.rev
    finance.update_ledger_entry(
        ledger.pk, mode=PRIVATE, now=FINANCE_NOW, changes={"note": "Ghi chú sửa"}
    )
    ledger.refresh_from_db()

    deliver(
        desktop,
        [
            item(
                "vault.tag", tag.pk, base=tag_base, rev=new_id(), record=None, operation="tombstone"
            ),
            item(
                "finance.ledgerentry",
                ledger.pk,
                base=ledger_base,
                rev=new_id(),
                record=None,
                operation="tombstone",
            ),
        ],
    )
    assert services.apply_received(now=NOW) == 1
    assert _open_conflict(tag.pk).kind == ConflictKind.DELETED_THERE
    assert _open_conflict(ledger.pk).kind == ConflictKind.DELETED_THERE
    assert Tag.objects.get(pk=tag.pk).name == "Tag Sửa"
    assert LedgerEntry.objects.get(pk=ledger.pk).note == "Ghi chú sửa"


@pytest.mark.django_db
def test_a_stored_conflict_with_old_written_ms_is_retried(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    theirs = Tag(id=uuid4(), group=group, name=mine.name, normalized=mine.normalized, rev=new_id())
    row = {f.attname: getattr(theirs, f.attname) for f in Tag._meta.local_concrete_fields}
    deliver(
        desktop,
        [
            item(
                "vault.tag",
                theirs.pk,
                base=None,
                rev=theirs.rev,
                record={"model": "vault.tag", "row": row},
            )
        ],
    )
    services.apply_received(now=NOW)
    conflict = _open_conflict(theirs.pk)
    with_legacy = dict(conflict.incoming_item(), _written_ms=1_700_000_000_000)
    Conflict.objects.filter(pk=conflict.pk).update(incoming=json.dumps(with_legacy))

    vault.rename_tag(mine.pk, mode=PRIVATE, name="Khác")
    services.apply_received(now=NOW)

    assert Tag.objects.get(pk=theirs.pk).rev == theirs.rev
    conflict.refresh_from_db()
    assert conflict.closed_how == ConflictClosed.APPLIED_AFTER_CLASH


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
def test_a_stored_conflict_with_old_written_ms_can_be_resolved(desktop: Path, choice: str) -> None:
    story = make_fiction("Truyện có _written_ms CANARY-PRIVATE")
    _, edit = _laptop_edit(story.pk, rating=5)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    conflict = _open_conflict(story.pk)
    with_legacy = dict(conflict.incoming_item(), _written_ms=1_700_000_000_000)
    Conflict.objects.filter(pk=conflict.pk).update(incoming=json.dumps(with_legacy))

    services.apply_received(now=NOW)
    assert "_written_ms" in Conflict.objects.get(pk=conflict.pk).incoming_item()
    seen = _resolve_seen(conflict)
    if choice == "keep":
        services.keep_here(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)
        assert Entry.objects.get(pk=story.pk).rating == 2
        assert Conflict.objects.get(pk=conflict.pk).closed_how == ConflictClosed.KEPT_HERE
    else:
        services.take_there(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)
        assert Entry.objects.get(pk=story.pk).rating == 5
        assert Conflict.objects.get(pk=conflict.pk).closed_how == ConflictClosed.TOOK_THERE


@pytest.mark.django_db
def test_clean_delete_applies_without_hiding_other_records(desktop: Path) -> None:
    gone_story = make_fiction("Truyện xóa sạch")
    kept_story = make_fiction("Truyện giữ nguyên")
    [kept_photo, gone_photo] = media_services.add_media(
        kept_story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="yellow"))],
        private=False,
    )
    assert kept_photo.is_primary

    deliver(
        desktop,
        [
            item(
                ENTRY_ENTITY,
                gone_story.pk,
                base=gone_story.rev,
                rev=new_id(),
                record=None,
                operation="tombstone",
            ),
            item(
                MEDIA_ENTITY,
                gone_photo.pk,
                base=gone_photo.rev,
                rev=new_id(),
                record=None,
                operation="tombstone",
            ),
        ],
    )
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=gone_story.pk).exists()
    assert not Media.objects.filter(pk=gone_photo.pk).exists()
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=kept_story.pk).exists()
    kept_photo.refresh_from_db()
    assert (kept_photo.is_private, kept_photo.is_primary) == (False, True)
    assert [row.pk for row in media_selectors.list_media(kept_story.pk, mode=PUBLIC)] == [
        kept_photo.pk
    ]


# --- waiting peer deletes hide at once (pre9-7) ---------------------------------------


@pytest.mark.django_db
def test_waiting_delete_beside_refused_item_hides_entry_and_image_but_not_tag(
    desktop: Path,
) -> None:
    public_client = make_owner_client()
    story = make_fiction("Truyện xóa chờ áp dụng CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    host = make_fiction("Truyện giữ ảnh", override=Sensitivity.PUBLIC)
    [photo] = media_services.add_media(
        host.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    assert photo.is_primary
    group = vault.create_group(mode=PRIVATE, name="Nhóm xóa")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag xóa")
    story_rev, photo_rev = story.rev, photo.rev

    deliver(
        desktop,
        [
            item(ENTRY_ENTITY, story.pk, base=story_rev, rev=new_id(), record=None,
                 operation="tombstone"),
            item(MEDIA_ENTITY, photo.pk, base=photo_rev, rev=new_id(), record=None,
                 operation="tombstone"),
            item("vault.tag", tag.pk, base=tag.rev, rev=new_id(), record=None,
                 operation="tombstone"),
            {},
        ],
    )  # fmt: skip

    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=1)
    assert waiting.pending_hides == {str(story.pk): False, f"{MEDIA_ENTITY}:{photo.pk}": False}
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    story.refresh_from_db()
    assert story.rev == story_rev
    photo.refresh_from_db()
    assert (photo.is_private, photo.is_primary, photo.rev) == (True, False, photo_rev)
    _assert_media_hidden_in_public(public_client, host.pk, photo.pk)
    assert Tag.objects.filter(pk=tag.pk).exists()

    assert services.apply_received(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    _assert_media_hidden_in_public(public_client, host.pk, photo.pk)

    # The bundle file vanishes: both stay hidden from the saved pending hides.
    (desktop / bundle.bundle_file_name("laptop", 1)).unlink()
    assert services.apply_received(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    _assert_media_hidden_in_public(public_client, host.pk, photo.pk)


@pytest.mark.django_db
def test_waiting_delete_keeps_nsfw_hide_from_same_bundle(desktop: Path) -> None:
    story = make_fiction("Truyện NSFW và xóa CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    _, nsfw_edit = _laptop_edit(story.pk, nsfw=True)
    gone = item(
        ENTRY_ENTITY, story.pk, base=nsfw_edit["rev"], rev=new_id(), record=None,
        operation="tombstone",
    )  # fmt: skip
    deliver(desktop, [nsfw_edit, gone, {}])

    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=1)
    assert waiting.pending_hides == {str(story.pk): True}
    assert Entry.objects.get(pk=story.pk).nsfw is True


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
def test_waiting_delete_becomes_conflict_and_resolves_each_way(desktop: Path, choice: str) -> None:
    public_client = make_owner_client()
    story = make_fiction("Truyện xóa xung đột CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    host = make_fiction("Truyện chứa ảnh", override=Sensitivity.PUBLIC)
    [first, photo] = media_services.add_media(
        host.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=private_picture(color="blue"))],
        private=False,
    )
    story_base, photo_base = story.rev, photo.rev
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=T0)
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=True)
    story.refresh_from_db()
    photo.refresh_from_db()
    story_edited, photo_edited = story.rev, photo.rev

    tombstones = [
        item(ENTRY_ENTITY, story.pk, base=story_base, rev=new_id(), record=None,
             operation="tombstone"),
        item(MEDIA_ENTITY, photo.pk, base=photo_base, rev=new_id(), record=None,
             operation="tombstone"),
    ]  # fmt: skip
    deliver(desktop, [*tombstones, {}])
    assert services.apply_received(now=NOW) == 0
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    _assert_media_hidden_in_public(public_client, host.pk, photo.pk)

    repaired = bundle.make_bundle(tombstones, machine="laptop", sequence=1, now=NOW, secret=SECRET)
    (desktop / bundle.bundle_file_name("laptop", 1)).write_bytes(repaired)
    assert services.apply_received(now=NOW) == 1

    story_conflict = _open_conflict(story.pk)
    photo_conflict = _open_conflict(photo.pk)
    assert (story_conflict.kind, photo_conflict.kind) == (
        ConflictKind.DELETED_THERE, ConflictKind.DELETED_THERE
    )  # fmt: skip
    assert Entry.objects.get(pk=story.pk).rev == story_edited
    assert Media.objects.get(pk=photo.pk).rev == photo_edited

    if choice == "keep":
        services.keep_here(
            story_conflict.pk, mode=PRIVATE, seen=_resolve_seen(story_conflict), now=NOW
        )
        services.keep_here(
            photo_conflict.pk, mode=PRIVATE, seen=_resolve_seen(photo_conflict), now=NOW
        )
        assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
        photo.refresh_from_db()
        assert (photo.is_private, photo.is_primary) == (True, False)
        _assert_media_hidden_in_public(public_client, host.pk, photo.pk)
    else:
        services.take_there(
            story_conflict.pk, mode=PRIVATE, seen=_resolve_seen(story_conflict), now=NOW
        )
        services.take_there(
            photo_conflict.pk, mode=PRIVATE, seen=_resolve_seen(photo_conflict), now=NOW
        )
        assert not Entry.objects.filter(pk=story.pk).exists()
        assert not Media.objects.filter(pk=photo.pk).exists()
    first.refresh_from_db()
    assert not first.is_private


@pytest.mark.django_db
def test_clean_delete_leaves_no_conflict_or_waiting_hide(desktop: Path) -> None:
    story = make_fiction("Truyện xóa sạch không còn ẩn chờ", override=Sensitivity.PUBLIC)
    host = make_fiction("Truyện giữ lại", override=Sensitivity.PUBLIC)
    [photo] = media_services.add_media(
        host.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="green"))], private=False
    )
    deliver(
        desktop,
        [
            item(ENTRY_ENTITY, story.pk, base=story.rev, rev=new_id(), record=None,
                 operation="tombstone"),
            item(MEDIA_ENTITY, photo.pk, base=photo.rev, rev=new_id(), record=None,
                 operation="tombstone"),
        ],
    )  # fmt: skip
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.exists()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=1).pending_hides == {}
    assert selectors.pending_record_hide(ENTRY_ENTITY, story.pk, mode=PRIVATE) is None
    assert selectors.pending_record_hide(MEDIA_ENTITY, photo.pk, mode=PRIVATE) is None


@pytest.mark.django_db
@pytest.mark.parametrize("peer_override", [Sensitivity.PUBLIC, Sensitivity.PRIVATE])
def test_delete_in_two_then_record_back_in_three_keeps_peer_sensitivity(
    desktop: Path, peer_override: Sensitivity
) -> None:
    story = make_fiction("Truyện xóa rồi quay lại CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    saved["entry"]["sensitivity_override"] = peer_override
    tombstone_rev = new_id()
    back_rev = new_id()
    gone = item(
        ENTRY_ENTITY, story.pk, base=story.rev, rev=tombstone_rev, record=None,
        operation="tombstone",
    )  # fmt: skip
    back = item(
        ENTRY_ENTITY, story.pk, base=tombstone_rev, rev=back_rev,
        record=with_rev(saved, back_rev),
    )  # fmt: skip

    deliver(desktop, [], [gone], [back])
    assert services.apply_received(now=NOW) == 3

    assert not Conflict.objects.exists()
    assert Entry.objects.get(pk=story.pk).rev == back_rev
    is_public = vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert is_public == (peer_override == Sensitivity.PUBLIC)
    assert not ReceivedBundle.objects.exclude(pending_hides={}).exists()


@pytest.mark.django_db
def test_own_waiting_delete_does_not_hide_local_entry(desktop: Path) -> None:
    story = make_fiction("Truyện xóa trong gói của chính máy này", override=Sensitivity.PUBLIC)
    story_rev = story.rev
    gone = item(
        ENTRY_ENTITY, story.pk, base=story_rev, rev=new_id(), record=None, operation="tombstone"
    )
    desktop.mkdir(parents=True, exist_ok=True)
    for sequence, items in ((1, [{}]), (2, [gone])):
        data = bundle.make_bundle(
            items, machine="desktop", sequence=sequence, now=NOW, secret=SECRET
        )
        (desktop / bundle.bundle_file_name("desktop", sequence)).write_bytes(data)
        ReceivedBundle.objects.create(machine="desktop", sequence=sequence, received_at=NOW)

    assert services.apply_received(now=NOW) == 0
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert ReceivedBundle.objects.get(machine="desktop", sequence=2).pending_hides == {}
