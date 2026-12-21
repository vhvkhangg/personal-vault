"""Resolving a conflict: keep this machine's version or take the other's, for the whole
record; the result is written here and sent based on the other machine's rev
(docs/modules/sync.md → Slice 5)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import T0, make_fiction
from apps.media import selectors as media_selectors
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.people import services as people
from apps.people.models import Credit, CreditRole, Person, PersonRole, Relationship
from apps.people.tests.factories import make_person
from apps.sync import bundle, selectors, services
from apps.sync.models import (
    AppliedChange,
    Conflict,
    ConflictClosed,
    ConflictKind,
    ReceivedBundle,
    Tombstone,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, forget, item, record_now, with_rev
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import (
    ENTRY_ENTITY,
    Entry,
    EntryTag,
    NameLanguage,
    SyncChange,
    SyncOperation,
    Tag,
    TagGroup,
)
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (services.ResolveError, "Chưa giải quyết được xung đột này."),
        (services.ConflictNotFound, "Không tìm thấy xung đột này."),
        (
            services.ConflictStale,
            "Bản ghi vừa thay đổi hoặc xung đột đã đóng. Xem lại rồi chọn lại.",
        ),
        (
            services.TakeMissingLink,
            "Chưa lấy được bản máy kia: thiếu một bản ghi mà nó liên kết tới. "
            "Nếu bản ghi đó cũng đang chờ trong danh sách xung đột, hãy xử lý nó trước; "
            "nếu không, chờ nó đồng bộ về rồi chọn lại.",
        ),
        (
            services.TakeDeleteNotSent,
            "Chưa lấy được bản máy kia: máy này vừa xóa bản ghi và chưa gửi đi. "
            "Đồng bộ trước rồi chọn lại.",
        ),
        (
            services.TakeLinkDeleted,
            "Chưa lấy được bản máy kia: nó liên kết tới một bản ghi đã xóa ở máy này. "
            "Chọn “Giữ bản máy này” để xóa nó ở máy kia.",
        ),
        (
            services.TakeClash,
            "Chưa lấy được bản máy kia: nó trùng hoặc vướng một bản ghi ở máy này. "
            "Sửa hoặc xóa bản ghi đó trước, hoặc chọn “Giữ bản máy này”.",
        ),
        (
            services.IncomingRefused,
            "Bản máy kia có dữ liệu mà app này không nhận, nên chỉ giữ được bản máy này.",
        ),
    ],
)
def test_resolve_errors_have_complete_public_messages(
    error: type[services.ResolveError], message: str
) -> None:
    assert error.public_message == message


@pytest.fixture
def desktop(keys: FakeKeys, drive: Path) -> Path:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return drive


def _laptop_edit(entry_id: UUID, **entry_fields: Any) -> dict[str, Any]:
    """An edit the laptop made to the entry as this machine has it now."""
    record = record_now(ENTRY_ENTITY, entry_id)
    assert record is not None
    base = record["entry"]["rev"]
    record["entry"].update(entry_fields)
    rev = new_id()
    return item(ENTRY_ENTITY, entry_id, base=base, rev=rev, record=with_rev(record, rev))


def _laptop_delete(entry_id: UUID, *, base: UUID) -> dict[str, Any]:
    return item(ENTRY_ENTITY, entry_id, base=base, rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip


def _arrive(drive: Path, *items: dict[str, Any]) -> None:
    deliver(drive, list(items))
    services.apply_received(now=NOW)


def _conflict(entity_id: UUID) -> Conflict:
    return Conflict.objects.get(entity_id=entity_id, closed_at__isnull=True)


def _seen(conflict: Conflict) -> services.Seen:
    """The revs and new-here digest the conflict page shows, as its form sends them back."""
    detail = selectors.conflict_detail(conflict.id, mode=PRIVATE)
    assert detail is not None
    return services.Seen(
        here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest
    )


def _keep(conflict: Conflict) -> None:
    services.keep_here(conflict.id, mode=PRIVATE, seen=_seen(conflict), now=NOW)


def _take(conflict: Conflict) -> None:
    services.take_there(conflict.id, mode=PRIVATE, seen=_seen(conflict), now=NOW)


@pytest.mark.django_db
def test_taking_a_peer_record_enforces_its_verified_pending_hide(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    remote = _laptop_edit(story.pk, rating=3)
    earlier = new_id()
    remote["earlier_revs"] = [earlier]
    forget(story.pk)
    _arrive(desktop, remote)
    ReceivedBundle.objects.create(
        machine="laptop", sequence=2, received_at=NOW, pending_hides={str(story.pk): True}
    )

    _take(_conflict(story.pk))

    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=story.pk).nsfw
    applied = AppliedChange.objects.get(entity_id=story.pk)
    assert (applied.machine, applied.sequence) == ("laptop", 1)
    assert set(applied.revs) == set(map(str, (remote["base_rev"], earlier, remote["rev"])))


def _unsent(entity_id: UUID) -> list[SyncChange]:
    return list(SyncChange.objects.filter(entity_id=entity_id, sent_at__isnull=True))


def _only_change(entity_id: UUID, *, base: object, operation: str) -> SyncChange:
    """The resolution is the record's one unsent change, based on the other's rev."""
    [change] = _unsent(entity_id)
    assert (str(change.base_rev), change.operation) == (str(base), operation)
    return change


def _closed(entity_id: UUID, how: ConflictClosed) -> None:
    conflict = Conflict.objects.get(entity_id=entity_id)
    assert (conflict.closed_how, conflict.closed_at) == (how, NOW)


def _both_edited(
    drive: Path, name: str = "Truyện thử", **there: Any
) -> tuple[Entry, dict[str, Any]]:
    story = make_fiction(name)
    edit = _laptop_edit(story.pk, rating=5, **there)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    _arrive(drive, edit)
    return story, edit


# --- each kind, each choice ----------------------------------------------------------


@pytest.mark.django_db
def test_keeping_this_version_of_a_both_edited_record(desktop: Path) -> None:
    story, edit = _both_edited(desktop)
    other = make_fiction("Khác")
    before = Entry.objects.get(pk=story.pk).rev
    _keep(_conflict(story.pk))
    here = Entry.objects.get(pk=story.pk)
    assert here.rating == 2
    assert here.rev not in (before, edit["rev"])  # a new rev
    change = _only_change(story.pk, base=edit["rev"], operation=SyncOperation.UPSERT)
    assert change.rev == here.rev
    assert _unsent(other.pk) != []  # other records' changes are left as they are
    _closed(story.pk, ConflictClosed.KEPT_HERE)


@pytest.mark.django_db
def test_taking_the_other_version_of_a_both_edited_record(desktop: Path) -> None:
    story, edit = _both_edited(desktop)
    _take(_conflict(story.pk))
    here = Entry.objects.get(pk=story.pk)
    assert here.rating == 5
    assert here.rev != edit["rev"]
    change = _only_change(story.pk, base=edit["rev"], operation=SyncOperation.UPSERT)
    assert change.rev == here.rev
    _closed(story.pk, ConflictClosed.TOOK_THERE)


def _deleted_here(drive: Path) -> tuple[Entry, dict[str, Any]]:
    story = make_fiction()
    edit = _laptop_edit(story.pk, rating=5)
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    services.push(now=NOW)  # a sync pushes before it applies: the delete has travelled
    _arrive(drive, edit)
    assert _conflict(story.pk).kind == ConflictKind.DELETED_HERE
    return story, edit


@pytest.mark.django_db
def test_keeping_a_delete_made_here_deletes_it_there(desktop: Path) -> None:
    story, edit = _deleted_here(desktop)
    _keep(_conflict(story.pk))
    assert not Entry.objects.filter(pk=story.pk).exists()
    _only_change(story.pk, base=edit["rev"], operation=SyncOperation.TOMBSTONE)
    _closed(story.pk, ConflictClosed.KEPT_HERE)


@pytest.mark.django_db
def test_taking_an_edit_over_a_delete_made_here_restores_it(desktop: Path) -> None:
    story, edit = _deleted_here(desktop)
    _take(_conflict(story.pk))
    assert Entry.objects.get(pk=story.pk).rating == 5
    _only_change(story.pk, base=edit["rev"], operation=SyncOperation.UPSERT)
    found = vault_selectors.search_global("Truyện", mode=PRIVATE, tag_ids=())
    assert story.pk in [e.pk for group in found.groups for e in group.items]


def _deleted_there(drive: Path) -> tuple[Entry, dict[str, Any]]:
    story = make_fiction()
    gone = _laptop_delete(story.pk, base=story.rev)
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    _arrive(drive, gone)
    assert _conflict(story.pk).kind == ConflictKind.DELETED_THERE
    return story, gone


@pytest.mark.django_db
def test_keeping_an_edit_over_a_delete_made_there_restores_it_there(desktop: Path) -> None:
    story, gone = _deleted_there(desktop)
    _keep(_conflict(story.pk))
    here = Entry.objects.get(pk=story.pk)
    change = _only_change(story.pk, base=gone["rev"], operation=SyncOperation.UPSERT)
    assert (here.rating, here.rev) == (2, change.rev)


@pytest.mark.django_db
def test_taking_a_delete_made_there_deletes_it_here(desktop: Path) -> None:
    story, gone = _deleted_there(desktop)
    _take(_conflict(story.pk))
    assert not Entry.objects.filter(pk=story.pk).exists()
    _only_change(story.pk, base=gone["rev"], operation=SyncOperation.TOMBSTONE)
    assert not Tombstone.objects.filter(entity_id=story.pk).exists()  # the outbox has it
    _closed(story.pk, ConflictClosed.TOOK_THERE)


def _never_here(drive: Path) -> tuple[Entry, dict[str, Any]]:
    story = make_fiction()
    edit = _laptop_edit(story.pk, rating=5)
    forget(story.pk)
    _arrive(drive, edit)
    assert _conflict(story.pk).kind == ConflictKind.NEVER_HERE
    return story, edit


@pytest.mark.django_db
def test_keeping_nothing_over_a_record_never_here_deletes_it_there(desktop: Path) -> None:
    story, edit = _never_here(desktop)
    _keep(_conflict(story.pk))
    assert not Entry.objects.filter(pk=story.pk).exists()
    _only_change(story.pk, base=edit["rev"], operation=SyncOperation.TOMBSTONE)


@pytest.mark.django_db
def test_taking_a_record_never_here_adds_it(desktop: Path) -> None:
    story, edit = _never_here(desktop)
    _take(_conflict(story.pk))
    assert Entry.objects.get(pk=story.pk).rating == 5
    _only_change(story.pk, base=edit["rev"], operation=SyncOperation.UPSERT)


def _clash(drive: Path) -> tuple[Tag, Tag]:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    theirs = Tag(id=uuid4(), group=group, name=mine.name, normalized=mine.normalized, rev=new_id())
    row = {f.attname: getattr(theirs, f.attname) for f in Tag._meta.local_concrete_fields}
    _arrive(drive, item("vault.tag", theirs.pk, base=None, rev=theirs.rev,
                        record={"model": "vault.tag", "row": row}))  # fmt: skip
    assert _conflict(theirs.pk).kind == ConflictKind.CLASH
    return mine, theirs


@pytest.mark.django_db
def test_taking_a_record_that_clashes_here_is_refused(desktop: Path) -> None:
    _, theirs = _clash(desktop)
    changes = SyncChange.objects.count()
    with pytest.raises(services.TakeClash):
        _take(_conflict(theirs.pk))
    assert not Tag.objects.filter(pk=theirs.pk).exists()
    assert SyncChange.objects.count() == changes
    assert _conflict(theirs.pk).closed_at is None


@pytest.mark.django_db
def test_taking_a_record_whose_clash_is_gone_adds_it(desktop: Path) -> None:
    mine, theirs = _clash(desktop)
    conflict = _conflict(theirs.pk)
    vault.rename_tag(mine.pk, mode=PRIVATE, name="Khác")  # no apply ran since: no retry
    _take(conflict)
    assert Tag.objects.filter(pk=theirs.pk).exists()


@pytest.mark.django_db
def test_keeping_nothing_over_a_clash_deletes_it_there(desktop: Path) -> None:
    _, theirs = _clash(desktop)
    _keep(_conflict(theirs.pk))
    _only_change(theirs.pk, base=theirs.rev, operation=SyncOperation.TOMBSTONE)
    assert not Tag.objects.filter(pk=theirs.pk).exists()


def _missing_link(drive: Path) -> Entry:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    story = make_fiction()
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    story_item = item(ENTRY_ENTITY, story.pk, base=None, rev=Entry.objects.get(pk=story.pk).rev,
                      record=record_now(ENTRY_ENTITY, story.pk))  # fmt: skip
    forget(story.pk)
    Tag.objects.filter(pk=tag.pk).delete()
    SyncChange.objects.filter(entity_id=tag.pk).delete()
    _arrive(drive, story_item)
    assert _conflict(story.pk).kind == ConflictKind.MISSING_LINK
    return story


@pytest.mark.django_db
def test_taking_a_record_whose_link_is_missing_is_refused(desktop: Path) -> None:
    story = _missing_link(desktop)
    with pytest.raises(services.TakeMissingLink):
        _take(_conflict(story.pk))
    assert not Entry.objects.filter(pk=story.pk).exists()
    assert _conflict(story.pk).closed_at is None


@pytest.mark.django_db
def test_keeping_nothing_over_a_missing_link_deletes_it_there(desktop: Path) -> None:
    story = _missing_link(desktop)
    _keep(_conflict(story.pk))
    _only_change(story.pk, base=_conflict_rev(story.pk), operation=SyncOperation.TOMBSTONE)


def _conflict_rev(entity_id: UUID) -> str:
    return str(Conflict.objects.get(entity_id=entity_id).incoming_item()["rev"])


# --- never un-hide by resolving -------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("hide", "kept"),
    [
        ({"sensitivity_override": Sensitivity.PRIVATE}, "sensitivity_override"),
        ({"nsfw": True}, "nsfw"),
    ],
)
def test_taking_a_visible_version_keeps_this_machines_hide(
    desktop: Path, hide: dict[str, Any], kept: str
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    edit = _laptop_edit(story.pk, rating=5, sensitivity_override=Sensitivity.PUBLIC)
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=hide.get("sensitivity_override"),
                          nsfw=hide.get("nsfw", False), now=T0)  # fmt: skip
    _arrive(desktop, edit)
    _take(_conflict(story.pk))
    here = Entry.objects.get(pk=story.pk)
    assert here.rating == 5
    assert getattr(here, kept) == hide[kept]
    assert story.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]


@pytest.mark.django_db
def test_keeping_a_version_unhidden_here_takes_the_other_machines_hide(desktop: Path) -> None:
    story, _ = _both_edited(desktop, "Truyện CANARY-PRIVATE",
                            sensitivity_override=Sensitivity.PRIVATE)  # fmt: skip
    # Hidden on arrival (slice 4); the owner then shows it again here.
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=T0)
    _keep(_conflict(story.pk))
    assert Entry.objects.get(pk=story.pk).sensitivity_override == Sensitivity.PRIVATE
    assert story.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]


# --- refusals ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize("choose", [services.keep_here, services.take_there])
def test_a_stale_page_changes_nothing(desktop: Path, choose: Any) -> None:
    story, _ = _both_edited(desktop)
    conflict = _conflict(story.pk)
    seen = _seen(conflict)
    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=T0)  # edited here since
    with pytest.raises(services.ConflictStale):
        choose(conflict.id, mode=PRIVATE, seen=seen, now=NOW)
    stale_there = services.Seen(here=_seen(conflict).here, there=new_id())
    with pytest.raises(services.ConflictStale):
        choose(conflict.id, mode=PRIVATE, seen=stale_there, now=NOW)
    assert Entry.objects.get(pk=story.pk).rating == 3
    assert _conflict(story.pk).closed_at is None


@pytest.mark.django_db
def test_a_closed_conflict_cannot_be_resolved_again(desktop: Path) -> None:
    story, _ = _both_edited(desktop)
    conflict = _conflict(story.pk)
    seen = _seen(conflict)
    services.keep_here(conflict.id, mode=PRIVATE, seen=seen, now=NOW)
    with pytest.raises(services.ConflictStale):
        services.take_there(conflict.id, mode=PRIVATE, seen=seen, now=NOW)
    assert Entry.objects.get(pk=story.pk).rating == 2


@pytest.mark.django_db
@pytest.mark.parametrize("choose", [services.keep_here, services.take_there])
def test_public_mode_cannot_resolve(desktop: Path, choose: Any) -> None:
    story, _ = _both_edited(desktop)
    conflict = _conflict(story.pk)
    with pytest.raises(services.ConflictNotFound):
        choose(conflict.id, mode=PUBLIC, seen=_seen(conflict), now=NOW)
    with pytest.raises(services.ConflictNotFound):
        choose(uuid4(), mode=PRIVATE, seen=_seen(conflict), now=NOW)
    assert _conflict(story.pk).closed_at is None


# --- what the other machine receives ---------------------------------------------------


@pytest.mark.django_db
def test_the_pushed_item_is_based_on_the_other_machines_rev(desktop: Path) -> None:
    story, edit = _both_edited(desktop)
    _keep(_conflict(story.pk))
    sequence = services.push(now=NOW)
    assert sequence is not None
    sealed = (desktop / bundle.bundle_file_name("desktop", sequence)).read_bytes()
    opened = bundle.read_bundle(sealed, secret=SECRET)
    [sent] = [c for c in opened.changes if c["id"] == str(story.pk)]
    here = Entry.objects.get(pk=story.pk)
    assert (sent["base_rev"], sent["rev"]) == (str(edit["rev"]), str(here.rev))
    assert sent["record"]["entry"]["rating"] == 2


@pytest.mark.django_db
def test_the_laptops_next_edit_after_a_resolution_applies(desktop: Path) -> None:
    story, _ = _both_edited(desktop)
    _keep(_conflict(story.pk))
    _arrive(desktop, _laptop_edit(story.pk, rating=4))  # the laptop applied it, then edited
    assert Entry.objects.get(pk=story.pk).rating == 4
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()


@pytest.mark.django_db
def test_resolving_on_both_machines_makes_one_new_conflict(desktop: Path) -> None:
    story, _ = _both_edited(desktop)
    ours_before = Entry.objects.get(pk=story.pk).rev
    _keep(_conflict(story.pk))
    record = record_now(ENTRY_ENTITY, story.pk) or {}
    record["entry"]["rating"] = 5
    rev = new_id()  # the laptop kept its own version too, based on our old rev
    _arrive(desktop, item(ENTRY_ENTITY, story.pk, base=ours_before, rev=rev,
                          record=with_rev(record, rev)))  # fmt: skip
    assert _conflict(story.pk).kind == ConflictKind.BOTH_EDITED
    assert Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).count() == 1


# --- never un-hide: every pair of states, each choice -------------------------------------
# An exhaustive table over a small finite space (stronger than sampling it): "the result is
# PRIVATE when either version is"; a version deleted on one machine has an unknown
# sensitivity, so it counts as PRIVATE; two PUBLIC versions stay PUBLIC (positive control).

STATES = ["public", "private", "nsfw", "deleted"]
_SENSITIVITY: dict[str, dict[str, Any]] = {
    "public": {"sensitivity_override": None, "nsfw": False},
    "private": {"sensitivity_override": Sensitivity.PRIVATE, "nsfw": False},
    "nsfw": {"sensitivity_override": None, "nsfw": True},
}


def _make_here(story: Entry, state: str) -> None:
    if state == "deleted":
        vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
        vault.purge_entry(story.pk, mode=PRIVATE)
        services.push(now=NOW)  # a sync pushes before it applies
        return
    vault.set_rating(story.pk, mode=PRIVATE, rating=2, now=T0)
    if state != "public":
        fields = _SENSITIVITY[state]
        vault.set_sensitivity(story.pk, mode=PRIVATE, override=fields["sensitivity_override"],
                              nsfw=fields["nsfw"], now=T0)  # fmt: skip


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
@pytest.mark.parametrize("there", STATES)
@pytest.mark.parametrize("here", STATES)
def test_resolving_never_unhides(desktop: Path, here: str, there: str, choice: str) -> None:
    if here == there == "deleted":
        pytest.skip("deleted on both machines: no conflict")
    story = make_fiction("Truyện CANARY-PRIVATE")
    base = Entry.objects.get(pk=story.pk).rev
    incoming = (
        _laptop_delete(story.pk, base=base) if there == "deleted"
        else _laptop_edit(story.pk, rating=5, **_SENSITIVITY[there])
    )  # fmt: skip
    _make_here(story, here)
    _arrive(desktop, incoming)
    conflict = _conflict(story.pk)
    (_keep if choice == "keep" else _take)(conflict)
    result = Entry.objects.filter(pk=story.pk).first()
    expect_missing = (here == "deleted" and choice == "keep") or (
        there == "deleted" and choice == "take"
    )
    assert (result is None) == expect_missing
    if result is None:
        return  # kept or took the delete: nothing left to show
    shown = story.pk in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]
    assert shown == (here == "public" and there == "public")
    if here == "nsfw":
        assert result.nsfw  # this machine's NSFW mark is kept, not only a hide


@pytest.mark.django_db
def test_a_record_brought_back_from_a_delete_here_is_sent_hidden(desktop: Path) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    edit = _laptop_edit(story.pk, rating=5)
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    services.push(now=NOW)  # the delete has travelled
    _arrive(desktop, edit)
    _take(_conflict(story.pk))
    sequence = services.push(now=NOW)
    assert sequence is not None
    sealed = (desktop / bundle.bundle_file_name("desktop", sequence)).read_bytes()
    [sent] = [c for c in bundle.read_bundle(sealed, secret=SECRET).changes
              if c["id"] == str(story.pk)]  # fmt: skip
    assert sent["record"]["entry"]["sensitivity_override"] == Sensitivity.PRIVATE


@pytest.mark.django_db
def test_taking_over_a_delete_not_sent_yet_waits_for_a_sync(desktop: Path) -> None:
    """A purge here after the conflict opened: its cascade has not travelled, so taking
    waits until it has (then bringing it back there sends the links again)."""
    person, credit, _, _ = _person_with_links()
    _arrive(desktop, _laptop_edit(person.pk, rating=5))  # no conflict: applied
    edit = _laptop_edit(person.pk, rating=4)
    vault.set_rating(person.pk, mode=PRIVATE, rating=2, now=T0)
    _arrive(desktop, edit)  # both edited
    vault.trash_entry(person.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(person.pk, mode=PRIVATE)
    conflict = _conflict(person.pk)
    with pytest.raises(services.TakeDeleteNotSent):
        _take(conflict)
    assert not Entry.objects.filter(pk=person.pk).exists()
    services.push(now=NOW)
    _take(conflict)
    assert Entry.objects.filter(pk=person.pk).exists()
    assert not Credit.objects.filter(pk=credit.pk).exists()  # comes back from the laptop


@pytest.mark.django_db
def test_taking_a_public_role_keeps_a_person_hidden_by_its_role_here(desktop: Path) -> None:
    person = make_person("Người CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    record = record_now(ENTRY_ENTITY, person.pk) or {}
    base, rev = record["entry"]["rev"], new_id()
    record["module"]["row"]["role"] = PersonRole.CREATOR  # PUBLIC by its role there
    edit = item(ENTRY_ENTITY, person.pk, base=base, rev=rev, record=with_rev(record, rev))
    vault.set_rating(person.pk, mode=PRIVATE, rating=2, now=T0)
    _arrive(desktop, edit)
    _take(_conflict(person.pk))
    assert Person.objects.get(pk=person.pk).role == PersonRole.CREATOR
    assert person.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]


# --- a record brought back: what the delete took with it travels again ---------------------


def _person_with_links() -> tuple[Person, Credit, Relationship, Entry]:
    """A person with a credit, a relationship and an account it holds."""
    person, friend = make_person("P"), make_person("Q")
    story = make_fiction()
    credit = people.add_credit(story.pk, mode=PRIVATE, person_id=person.pk,
                               role=CreditRole.AUTHOR)  # fmt: skip
    link = people.add_relationship(person.pk, mode=PRIVATE, other_id=friend.pk, kind="friend")
    platform = people.create_platform(mode=PRIVATE, name="Nền tảng")
    account = people.create_account(
        mode=PRIVATE, now=T0, names=[vault.NewName("Kênh", NameLanguage.VI)],
        platform_id=platform.pk, identity=people.AccountIdentity(handle="kenh"),
        person_id=person.pk,
    )  # fmt: skip
    return person, credit, link, account


def _sent_as_new(entity_id: UUID) -> SyncChange:
    [change] = _unsent(entity_id)
    assert change.base_rev is None
    return change


@pytest.mark.django_db
def test_keeping_a_record_deleted_there_sends_what_its_delete_took(desktop: Path) -> None:
    person, credit, link, account = _person_with_links()
    account_rev = Entry.objects.get(pk=account.pk).rev
    gone = _laptop_delete(person.pk, base=Entry.objects.get(pk=person.pk).rev)
    vault.set_rating(person.pk, mode=PRIVATE, rating=2, now=T0)
    _arrive(desktop, gone)
    _keep(_conflict(person.pk))
    assert _sent_as_new(credit.pk).rev == Credit.objects.get(pk=credit.pk).rev
    assert _sent_as_new(link.pk).rev == Relationship.objects.get(pk=link.pk).rev
    last = SyncChange.objects.filter(entity_id=account.pk).order_by("-id").first()
    assert last is not None
    assert (last.base_rev, last.rev) == (account_rev, Entry.objects.get(pk=account.pk).rev)


@pytest.mark.django_db
def test_a_record_the_laptop_brought_back_sends_what_its_delete_took(desktop: Path) -> None:
    """The laptop deleted P, this machine edited it, and the laptop resolved it by taking
    this machine's version: applying that here sends P's links again."""
    person, credit, _, _ = _person_with_links()
    gone = _laptop_delete(person.pk, base=Entry.objects.get(pk=person.pk).rev)
    vault.set_rating(person.pk, mode=PRIVATE, rating=2, now=T0)
    _arrive(desktop, gone)
    assert _conflict(person.pk).kind == ConflictKind.DELETED_THERE
    _arrive(desktop, _laptop_edit(person.pk, rating=3))  # based on this machine's rev
    assert Conflict.objects.get(entity_id=person.pk).closed_how == ConflictClosed.RESOLVED_THERE
    assert _sent_as_new(credit.pk).rev == Credit.objects.get(pk=credit.pk).rev


@pytest.mark.django_db
def test_taking_drops_a_tag_link_to_a_tag_deleted_here(desktop: Path) -> None:
    """The laptop's new tag clashed here and its story waits for it; keeping this machine's
    side deletes the tag there (and its links, by the cascade): taking the story then
    writes it without that link, as the laptop will have it."""
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    mine = vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")
    theirs = Tag(id=uuid4(), group=group, name=mine.name, normalized=mine.normalized, rev=new_id())
    row = {f.attname: getattr(theirs, f.attname) for f in Tag._meta.local_concrete_fields}
    story = make_fiction()
    record = record_now(ENTRY_ENTITY, story.pk) or {}
    tag_link = {"id": str(uuid4()), "entry_id": str(story.pk), "tag_id": str(theirs.pk)}
    record["children"]["vault.entrytag"] = [tag_link]
    rev = new_id()
    forget(story.pk)
    tag_item = item("vault.tag", theirs.pk, base=None, rev=theirs.rev,
                    record={"model": "vault.tag", "row": row})  # fmt: skip
    story_item = item(ENTRY_ENTITY, story.pk, base=None, rev=rev, record=with_rev(record, rev))
    _arrive(desktop, tag_item, story_item)
    assert _conflict(story.pk).kind == ConflictKind.MISSING_LINK
    _keep(_conflict(theirs.pk))
    _take(_conflict(story.pk))
    assert Entry.objects.filter(pk=story.pk).exists()
    assert not EntryTag.objects.filter(entry_id=story.pk).exists()


@pytest.mark.django_db
def test_taking_a_record_whose_own_link_was_deleted_here_is_refused(desktop: Path) -> None:
    person, story = make_person("P"), make_fiction()
    credit = people.add_credit(story.pk, mode=PRIVATE, person_id=person.pk,
                               role=CreditRole.AUTHOR)  # fmt: skip
    record = record_now("people.credit", credit.pk)
    vault.trash_entry(person.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(person.pk, mode=PRIVATE)  # its credit goes with it here
    SyncChange.objects.filter(entity_id=credit.pk).delete()
    _arrive(desktop, item("people.credit", credit.pk, base=None, rev=credit.rev, record=record))
    with pytest.raises(services.TakeLinkDeleted):
        _take(_conflict(credit.pk))
    _keep(_conflict(credit.pk))  # deleted there too, as the cascade will do
    _only_change(credit.pk, base=credit.rev, operation=SyncOperation.TOMBSTONE)


@pytest.mark.django_db
def test_taking_a_clash_applies_the_records_waiting_for_it_at_once(desktop: Path) -> None:
    mine, theirs = _clash(desktop)
    story = make_fiction()
    record = record_now(ENTRY_ENTITY, story.pk) or {}
    record["children"]["vault.entrytag"] = [
        {"id": str(uuid4()), "entry_id": str(story.pk), "tag_id": str(theirs.pk)}]  # fmt: skip
    rev = new_id()
    forget(story.pk)
    _arrive(desktop, item(ENTRY_ENTITY, story.pk, base=None, rev=rev,
                          record=with_rev(record, rev)))  # fmt: skip
    assert _conflict(story.pk).kind == ConflictKind.MISSING_LINK
    vault.rename_tag(mine.pk, mode=PRIVATE, name="Khác")
    _take(_conflict(theirs.pk))
    assert EntryTag.objects.filter(entry_id=story.pk, tag_id=theirs.pk).exists()


@pytest.mark.django_db
def test_taking_a_delete_blocked_here_is_refused(desktop: Path) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm Thử")
    vault.create_tag(group.pk, mode=PRIVATE, name="Thử Nghiệm")  # keeps the group here
    base = TagGroup.objects.get(pk=group.pk).rev
    vault.update_group(group.pk, mode=PRIVATE, name="Nhóm Mới", single_choice=False, position=0)
    _arrive(desktop, item("vault.taggroup", group.pk, base=base, rev=new_id(), record=None,
                          operation="tombstone"))  # fmt: skip
    with pytest.raises(services.TakeClash):
        _take(_conflict(group.pk))
    assert TagGroup.objects.filter(pk=group.pk).exists()


@pytest.mark.django_db
def test_a_stored_version_this_app_no_longer_reads(desktop: Path) -> None:
    """Taking it is refused; keeping this version still works and hides it (unknown)."""
    story, _ = _both_edited(desktop, "Truyện CANARY-PRIVATE")
    conflict = _conflict(story.pk)
    spoiled = conflict.incoming_item()
    spoiled["record"]["entry"]["rating"] = "năm"
    Conflict.objects.filter(pk=conflict.pk).update(incoming=json.dumps(spoiled))
    with pytest.raises(services.IncomingRefused):
        _take(conflict)
    _keep(conflict)
    assert story.pk not in [e.pk for e in vault_selectors.list_entries(mode=PUBLIC)]


# --- image hides: full matrix and another image already main ------------------------------

MEDIA_ENTITY = "media.media"


def _laptop_media_edit(media_id: UUID, *, is_private: bool, is_primary: bool) -> dict[str, Any]:
    record = record_now(MEDIA_ENTITY, media_id)
    assert record is not None
    base = record["row"]["rev"]
    record["row"]["is_private"] = is_private
    record["row"]["is_primary"] = is_primary
    rev = new_id()
    return item(MEDIA_ENTITY, media_id, base=base, rev=rev, record=with_rev(record, rev))


def _laptop_media_delete(media_id: UUID, *, base: UUID) -> dict[str, Any]:
    return item(MEDIA_ENTITY, media_id, base=base, rev=new_id(), record=None,
                operation="tombstone")  # fmt: skip


@pytest.mark.django_db
@pytest.mark.parametrize("choice", ["keep", "take"])
@pytest.mark.parametrize("there", ["public", "private", "deleted"])
@pytest.mark.parametrize("here", ["public", "public_main", "private", "deleted"])
def test_resolving_never_unhides_an_image(
    desktop: Path, here: str, there: str, choice: str
) -> None:
    if here == there == "deleted":
        pytest.skip("deleted on both machines: no conflict")
    story = make_fiction("Truyện có ảnh CANARY-PRIVATE")
    [first, photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=private_picture(color="blue"))],
        private=False,
    )
    assert first.is_primary
    assert not photo.is_primary
    base = photo.rev
    if there == "deleted":
        incoming = _laptop_media_delete(photo.pk, base=base)
    elif there == "private":
        incoming = _laptop_media_edit(photo.pk, is_private=True, is_primary=False)
    else:
        incoming = _laptop_media_edit(photo.pk, is_private=False, is_primary=False)

    if here == "deleted":
        media_services.delete_media(photo.pk, mode=PRIVATE)
        services.push(now=NOW)
    elif here == "private":
        media_services.set_private(photo.pk, mode=PRIVATE, private=True)
    elif here == "public_main":
        media_services.set_primary(photo.pk, mode=PRIVATE, primary=True)
    else:
        # Make a local edit that leaves photo public and non-main.
        media_services.set_primary(photo.pk, mode=PRIVATE, primary=True)
        media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)

    _arrive(desktop, incoming)
    conflict = _conflict(photo.pk)
    (_keep if choice == "keep" else _take)(conflict)

    result = Media.objects.filter(pk=photo.pk).first()
    expect_missing = (here == "deleted" and choice == "keep") or (
        there == "deleted" and choice == "take"
    )
    assert (result is None) == expect_missing
    if result is None:
        return  # kept or took the delete: nothing left to show
    both_public = here in {"public", "public_main"} and there == "public"
    shown = [row.pk for row in media_selectors.list_media(story.pk, mode=PUBLIC)]
    assert (photo.pk in shown) == both_public
    if not both_public:
        assert (result.is_private, result.is_primary) == (True, False)


@pytest.mark.django_db
@pytest.mark.parametrize("here_state", ["private", "deleted", "public"])
def test_taking_a_main_image_from_the_other_machine_when_another_is_already_main(
    desktop: Path, here_state: str
) -> None:
    story = make_fiction("Truyện có hai ảnh CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=False
    )
    assert photo.is_primary
    incoming = _laptop_media_edit(photo.pk, is_private=False, is_primary=True)

    if here_state == "deleted":
        media_services.delete_media(photo.pk, mode=PRIVATE)
        [other] = media_services.add_media(
            story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="green"))], private=False
        )
        services.push(now=NOW)
    elif here_state == "private":
        media_services.set_private(photo.pk, mode=PRIVATE, private=True)
        [other] = media_services.add_media(
            story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="green"))], private=False
        )
    else:
        [other] = media_services.add_media(
            story.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="green"))], private=False
        )
        media_services.set_primary(other.pk, mode=PRIVATE, primary=True)
    other.refresh_from_db()
    assert other.is_primary

    _arrive(desktop, incoming)
    conflict = _conflict(photo.pk)
    if here_state == "public":
        with pytest.raises(services.TakeClash):
            _take(conflict)
        return

    _take(conflict)
    saved = Media.objects.get(pk=photo.pk)
    other.refresh_from_db()
    assert (saved.is_private, saved.is_primary) == (True, False)
    assert other.is_primary
    assert photo.pk not in [row.pk for row in media_selectors.list_media(story.pk, mode=PUBLIC)]


@pytest.mark.django_db(transaction=True)
def test_keeping_a_story_deleted_there_hides_and_resends_its_images(
    desktop: Path, tmp_path: Path, settings: Settings
) -> None:
    """When a public story with images is deleted there and edited here, keeping it
    hides both images (their mark there is unknown) and resends them hidden and non-main,
    and replaying that bundle after a restore keeps them hidden and non-main."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    settings.APP_PORT = 0
    story = make_fiction("Truyện có ảnh xóa bên kia CANARY-PRIVATE")
    [main_photo, other_photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture()), upload(data=picture_bytes(color="blue"))],
        private=False,
    )
    assert (main_photo.is_private, main_photo.is_primary) == (False, True)
    assert (other_photo.is_private, other_photo.is_primary) == (False, False)
    assert services.push(now=NOW) == 1

    gone = _laptop_delete(story.pk, base=Entry.objects.get(pk=story.pk).rev)
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=T0)
    backup_name = services.backup_now(now=NOW)
    _arrive(desktop, gone)
    assert _conflict(story.pk).kind == ConflictKind.DELETED_THERE

    _keep(_conflict(story.pk))

    for photo in (main_photo, other_photo):
        photo.refresh_from_db()
        assert (photo.is_private, photo.is_primary) == (True, False)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    with pytest.raises(vault_selectors.EntryNotFound):
        media_selectors.list_media(story.pk, mode=PUBLIC)

    sequence = services.push(now=NOW)
    assert sequence is not None
    sealed = (desktop / bundle.bundle_file_name("desktop", sequence)).read_bytes()
    sent_by_id = {c["id"]: c for c in bundle.read_bundle(sealed, secret=SECRET).changes}
    for photo in (main_photo, other_photo):
        sent = sent_by_id[str(photo.pk)]
        assert sent["entity"] == MEDIA_ENTITY
        assert sent["operation"] == "upsert"
        assert sent["base_rev"] is None
        assert sent["record"]["row"]["is_private"] is True
        assert sent["record"]["row"]["is_primary"] is False

    db_path = data_dir / "vault.sqlite3"
    with closing(sqlite3.connect(db_path)) as out:
        connection.ensure_connection()
        connection.connection.backup(out)
    assert services.restore_backup(backup_name, now=NOW)
    with closing(sqlite3.connect(db_path)) as restored:
        restored.backup(connection.connection)

    for photo in (main_photo, other_photo):
        photo.refresh_from_db()
        assert (photo.is_private, photo.is_primary) == (True, False)
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW)
    assert list(media_selectors.list_media(story.pk, mode=PUBLIC)) == []
