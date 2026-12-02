"""Resolving a conflict: keep this machine's version or take the other's, for the whole
record; the result is written here and sent based on the other machine's rev
(docs/modules/sync.md → Slice 5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from apps.fiction.tests.factories import T0, make_fiction
from apps.sync import bundle, selectors, services
from apps.sync.models import Conflict, ConflictClosed, ConflictKind, Tombstone
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET, deliver, forget, item, record_now, with_rev
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, SyncOperation, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC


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
    """The revs the conflict page shows, as its form sends them back."""
    detail = selectors.conflict_detail(conflict.id, mode=PRIVATE)
    assert detail is not None
    return services.Seen(here=detail.here_rev, there=detail.there_rev)


def _keep(conflict: Conflict) -> None:
    services.keep_here(conflict.id, mode=PRIVATE, seen=_seen(conflict), now=NOW)


def _take(conflict: Conflict) -> None:
    services.take_there(conflict.id, mode=PRIVATE, seen=_seen(conflict), now=NOW)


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


def _both_edited(drive: Path, **there: Any) -> tuple[Entry, dict[str, Any]]:
    story = make_fiction()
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
    story, _ = _both_edited(desktop, sensitivity_override=Sensitivity.PRIVATE)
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
