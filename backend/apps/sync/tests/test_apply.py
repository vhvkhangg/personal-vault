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
from apps.film.tests.factories import make_film
from apps.finance import selectors as finance_reads
from apps.finance import services as finance
from apps.finance.models import LedgerEntry, LedgerFlow
from apps.finance.tests.factories import NOW as FINANCE_NOW
from apps.finance.tests.factories import make_category, make_wallet
from apps.media import selectors as media_selectors
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.people import selectors as people_reads
from apps.people import services as people
from apps.people.models import CreditRole, PersonRole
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
from shared.plain_json import encode
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
MEDIA_ENTITY = "media.media"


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
    original = source(url="https://before.test/CANARY-PRIVATE", name="Nguồn CANARY-PRIVATE")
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
def test_a_conflict_without_a_hide_changes_nothing_here(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5, nsfw=False)
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=T0)
    deliver(desktop, [edit])
    services.apply_received(now=NOW)
    here = Entry.objects.get(pk=story.pk)
    assert here.nsfw  # never un-hidden by a conflict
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
@pytest.mark.parametrize("created_at", ["bad timestamp", "2026-12-01T00:00:00"])
def test_a_bundle_with_a_bad_timestamp_is_refused_and_changes_nothing(
    desktop: Path, created_at: str
) -> None:
    story = make_fiction()
    before = record_now(ENTRY_ENTITY, story.pk)
    _, edit = _laptop_edit(story.pk, rating=5)
    payload = {
        "format": bundle.FORMAT, "version": bundle.VERSION, "machine": "laptop", "sequence": 1,
        "created_at": created_at, "schema": bundle.local_schema(), "changes": [edit],
        "gives_up": None, "asks": {},
    }  # fmt: skip
    sealed = adapters.seal(gzip.compress(json.dumps(payload, default=encode).encode()), SECRET)
    desktop.mkdir(parents=True)
    (desktop / bundle.bundle_file_name("laptop", 1)).write_bytes(sealed)

    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 0
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY
    assert record_now(ENTRY_ENTITY, story.pk) == before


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
def test_a_received_nsfw_mark_hides_the_record_everywhere_in_public_mode(desktop: Path) -> None:
    client = make_owner_client()
    person = make_person(
        "Nghệ sĩ Thử CANARY-PRIVATE",
        role=PersonRole.CREATOR,
        details=people.PersonDetails(relationships=["friend"], relationship_note="Bạn thử"),
    )
    movie = make_film("Phim Công Khai")
    [photo] = media_services.add_media(
        person.pk, mode=PRIVATE, files=[upload(data=private_picture())]
    )
    people.add_credit(movie.pk, mode=PRIVATE, person_id=person.pk, role=CreditRole.ACTOR)

    def shown() -> dict[str, bool]:
        found = vault_selectors.search_global("Nghệ sĩ Thử", mode=PUBLIC, tag_ids=())
        return {
            "list": vault_selectors.list_entries(mode=PUBLIC).filter(pk=person.pk).exists(),
            "search": person.pk in [e.pk for group in found.groups for e in group.items],
            "relationship": people_reads.list_people(mode=PUBLIC, relationship="friend")
            .filter(pk=person.pk)
            .exists(),
            "credit": bool(people_reads.list_credits(movie.pk, mode=PUBLIC)),
        }

    def image_answers() -> list[int]:
        urls = (f"/api/media/{photo.pk}/{size}" for size in ("file", "small"))
        return [client.get(url).status_code for url in urls]

    assert all(shown().values())
    assert image_answers() == [200, 200]

    _, edit = _laptop_edit(person.pk, nsfw=True)
    deliver(desktop, [edit])
    assert services.apply_received(now=NOW) == 1

    assert not any(shown().values())
    assert image_answers() == [404, 404]
    assert vault_selectors.list_entries(mode=PRIVATE).filter(pk=person.pk).exists()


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
        lambda i: i.update(entity="Vault.Entry"),  # the known name in another case
        lambda i: i["record"]["entry"].update(created_at=[]),  # a container, not a time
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


@pytest.mark.django_db
def test_a_bundle_applied_just_before_the_app_stops_leaves_no_problem(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    deliver(desktop, [edit], [])
    first = desktop / "laptop-000001.age"
    data = first.read_bytes()
    first.unlink()
    services.apply_received(now=NOW)
    assert SyncProblem.objects.get().sequence == 1
    first.write_bytes(data)

    class StopsAtTheSecond(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            if name == "laptop-000002.age":
                raise KeyboardInterrupt
            return super().read(name)

    monkeypatch.setattr(adapters, "sync_folder", lambda: StopsAtTheSecond(desktop))
    with pytest.raises(KeyboardInterrupt):
        services.apply_received(now=NOW)

    assert _applied() == [1]
    assert not SyncProblem.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("given_up", [False, True])
def test_a_problem_left_behind_by_a_finished_bundle_goes_at_the_next_run(
    desktop: Path, given_up: bool
) -> None:
    """An older app removed the row after the bundle's transaction, and could stop between."""
    ReceivedBundle.objects.create(
        machine="laptop", sequence=1, received_at=NOW, applied_at=NOW,
        given_up_at=NOW if given_up else None,
    )  # fmt: skip
    SyncProblem.objects.create(
        machine="laptop", sequence=1, kind=ProblemKind.CANNOT_APPLY, seen_at=NOW
    )
    services.apply_received(now=NOW)
    assert not SyncProblem.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("machine", "sequence", "kind"),
    [
        ("laptop", 1, ProblemKind.UNREADABLE),  # another kind
        ("laptop", 2, ProblemKind.CANNOT_APPLY),  # another number
        ("tablet", 1, ProblemKind.CANNOT_APPLY),  # another machine
    ],
)
def test_a_problem_that_is_not_about_a_finished_bundle_stays(
    desktop: Path, machine: str, sequence: int, kind: ProblemKind
) -> None:
    ReceivedBundle.objects.create(machine="laptop", sequence=1, received_at=NOW, applied_at=NOW)
    SyncProblem.objects.create(machine=machine, sequence=sequence, kind=kind, seen_at=NOW)
    services.apply_received(now=NOW)
    assert SyncProblem.objects.get().machine == machine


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


@pytest.mark.django_db
@pytest.mark.parametrize(
    "kind", [ConflictKind.BOTH_EDITED, ConflictKind.CLASH, ConflictKind.MISSING_LINK]
)
def test_an_image_edited_there_that_cannot_apply_waits_and_changes_nothing_here(
    desktop: Path, kind: ConflictKind
) -> None:
    story = make_fiction("Truyện có ảnh CANARY-PRIVATE")
    [main, photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture()), upload(data=picture_bytes(color="blue"))],
    )
    record = record_now(MEDIA_ENTITY, photo.pk)
    assert record is not None
    rev = new_id()
    edit = item(MEDIA_ENTITY, photo.pk, base=photo.rev, rev=rev, record=with_rev(record, rev))
    if kind == ConflictKind.BOTH_EDITED:
        media_services.set_primary(photo.pk, mode=PRIVATE, primary=True)
    elif kind == ConflictKind.CLASH:
        record["row"]["sha256"] = main.sha256
    else:
        record["row"]["entry_id"] = new_id()
    before = record_now(MEDIA_ENTITY, photo.pk)
    changes_before = SyncChange.objects.count()

    deliver(desktop, [edit])
    assert services.apply_received(now=NOW) == 1

    assert _open_conflict(photo.pk).kind == kind
    assert record_now(MEDIA_ENTITY, photo.pk) == before
    assert SyncChange.objects.count() == changes_before


# --- sync_now and status -----------------------------------------------------------


@pytest.mark.django_db
def test_sync_now_applies_what_it_receives(desktop: Path) -> None:
    story = make_fiction()
    _, edit = _laptop_edit(story.pk, rating=5)
    deliver(desktop, [edit])
    result = services.sync_now(now=NOW)
    assert result.applied == 1
    assert Entry.objects.get(pk=story.pk).rating == 5


@pytest.mark.django_db(transaction=True)
def test_no_file_is_opened_inside_a_transaction_while_bundles_are_applied(
    desktop: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deliver(desktop, [])
    data = (desktop / "laptop-000001.age").read_bytes()
    ReceivedBundle.objects.all().delete()
    real, inside = adapters.unseal, list[bool]()

    def unseal(asked: bytes, ring: str) -> bytes:
        if asked == data:
            inside.append(connection.in_atomic_block)
        return real(asked, ring)

    monkeypatch.setattr(adapters, "unseal", unseal)
    assert services.sync_now(now=NOW).applied == 1
    # Received, then applied: each opens the file, and neither holds SQLite's write lock.
    assert inside == [False, False]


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
    assert finance_reads.get_category(category.pk) == category
    assert finance_reads.get_ledger_entry(entry.pk, mode=PRIVATE) == saved


# --- a received delete of what was edited here ----------------------------------------


def _resolve_seen(conflict: Conflict) -> services.Seen:
    detail = selectors.conflict_detail(conflict.id, mode=PRIVATE)
    assert detail is not None
    return services.Seen(
        here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest
    )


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
    assert kept_photo.is_primary
    assert [row.pk for row in media_selectors.list_media(kept_story.pk, mode=PUBLIC)] == [
        kept_photo.pk
    ]


# --- waiting peer deletes -------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
def test_waiting_delete_becomes_conflict_and_resolves_each_way(desktop: Path, choice: str) -> None:
    story = make_fiction("Truyện xóa xung đột CANARY-PRIVATE")
    host = make_fiction("Truyện chứa ảnh")
    [first, photo] = media_services.add_media(
        host.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=private_picture(color="blue"))],
    )
    story_base, photo_base = story.rev, photo.rev
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=T0)
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=True)
    story.refresh_from_db()
    photo.refresh_from_db()
    here = record_now(ENTRY_ENTITY, story.pk), record_now(MEDIA_ENTITY, photo.pk)

    tombstones = [
        item(ENTRY_ENTITY, story.pk, base=story_base, rev=new_id(), record=None,
             operation="tombstone"),
        item(MEDIA_ENTITY, photo.pk, base=photo_base, rev=new_id(), record=None,
             operation="tombstone"),
    ]  # fmt: skip
    deliver(desktop, [*tombstones, {}])
    assert services.apply_received(now=NOW) == 0
    assert here == (record_now(ENTRY_ENTITY, story.pk), record_now(MEDIA_ENTITY, photo.pk))

    repaired = bundle.make_bundle(tombstones, machine="laptop", sequence=1, now=NOW, secret=SECRET)
    (desktop / bundle.bundle_file_name("laptop", 1)).write_bytes(repaired)
    assert services.apply_received(now=NOW) == 1

    story_conflict = _open_conflict(story.pk)
    photo_conflict = _open_conflict(photo.pk)
    assert (story_conflict.kind, photo_conflict.kind) == (
        ConflictKind.DELETED_THERE, ConflictKind.DELETED_THERE
    )  # fmt: skip
    assert here == (record_now(ENTRY_ENTITY, story.pk), record_now(MEDIA_ENTITY, photo.pk))

    if choice == "keep":
        services.keep_here(
            story_conflict.pk, mode=PRIVATE, seen=_resolve_seen(story_conflict), now=NOW
        )
        services.keep_here(
            photo_conflict.pk, mode=PRIVATE, seen=_resolve_seen(photo_conflict), now=NOW
        )
        story.refresh_from_db()
        assert (story.rating, story.nsfw) == (4, False)
        photo.refresh_from_db()
        assert photo.is_primary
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
    assert not first.is_primary


@pytest.mark.django_db
def test_clean_delete_changes_nothing_until_it_applies_without_a_conflict(desktop: Path) -> None:
    story = make_fiction("Truyện xóa sạch")
    host = make_fiction("Truyện giữ lại")
    [photo] = media_services.add_media(
        host.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="green"))]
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
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("peer_nsfw", [False, True])
def test_delete_in_two_then_record_back_in_three_keeps_the_peer_mark(
    desktop: Path, peer_nsfw: bool
) -> None:
    story = make_fiction("Truyện xóa rồi quay lại CANARY-PRIVATE")
    saved = record_now(ENTRY_ENTITY, story.pk)
    assert saved is not None
    saved["entry"]["nsfw"] = peer_nsfw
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
    assert is_public is not peer_nsfw
