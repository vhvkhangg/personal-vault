"""The outbox: every write records one change of the right record, in the writer's
transaction (docs/modules/sync.md → Slice 1)."""

from __future__ import annotations

import itertools
from uuid import UUID

import pytest

from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage, SyncChange, SyncOperation
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
ENTRY = "vault.entry"


def changes_of(entity_id: UUID) -> list[tuple[str, UUID | None, UUID, str]]:
    rows = SyncChange.objects.filter(entity_id=entity_id).order_by("id")
    return [(c.entity, c.base_rev, c.rev, c.operation) for c in rows]


def assert_chain(entity_id: UUID) -> None:
    """Each change starts from the rev the previous one ended at."""
    rows = list(SyncChange.objects.filter(entity_id=entity_id).order_by("id"))
    assert rows[0].base_rev is None
    for before, after in itertools.pairwise(rows):
        assert after.base_rev == before.rev


@pytest.mark.django_db
def test_creating_an_entry_records_a_new_record() -> None:
    story = make_fiction()  # the entry, then its first name: two writes, two changes
    rows = changes_of(story.pk)
    assert rows[0][:2] == (ENTRY, None)  # a new record
    assert rows[-1][2] == Entry.objects.get(pk=story.pk).rev
    assert {op for *_, op in rows} == {SyncOperation.UPSERT}
    assert_chain(story.pk)


@pytest.mark.django_db
def test_every_edit_records_a_change_from_the_previous_rev() -> None:
    story = make_fiction()
    before = len(changes_of(story.pk))
    vault.set_rating(story.pk, mode=PRIVATE, rating=7, now=T0)
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={"progress": "Chương 2"})
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.restore_entry(story.pk, mode=PRIVATE, now=T0)  # the trash is a field change
    rows = changes_of(story.pk)
    assert len(rows) == before + 4
    assert {op for *_, op in rows} == {SyncOperation.UPSERT}
    assert rows[-1][2] == Entry.objects.get(pk=story.pk).rev
    assert_chain(story.pk)


@pytest.mark.django_db
def test_an_empty_change_records_nothing() -> None:
    story = make_fiction()
    before = len(changes_of(story.pk))
    update_fiction(story.pk, mode=PRIVATE, now=T0, changes={})
    assert len(changes_of(story.pk)) == before


@pytest.mark.django_db
def test_a_child_write_records_its_entry() -> None:
    story = make_fiction()
    before = len(changes_of(story.pk))
    name = vault.add_name(
        story.pk, mode=PRIVATE, text="Tên khác", language=NameLanguage.EN, primary=False, now=T0
    )
    assert SyncChange.objects.filter(entity_id=name.pk).count() == 0  # no rev of its own
    assert len(changes_of(story.pk)) == before + 1
    assert_chain(story.pk)


@pytest.mark.django_db
def test_purging_records_a_tombstone_from_the_last_rev() -> None:
    story = make_fiction()
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    last = Entry.objects.get(pk=story.pk).rev
    vault.purge_entry(story.pk, mode=PRIVATE)
    entity, base, rev, operation = changes_of(story.pk)[-1]
    assert (entity, base, operation) == (ENTRY, last, SyncOperation.TOMBSTONE)
    assert rev != last
    assert_chain(story.pk)


@pytest.mark.django_db
def test_emptying_the_trash_records_one_tombstone_per_entry() -> None:
    stories = [make_fiction(f"Truyện {n}") for n in range(3)]
    for story in stories[:2]:
        vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.empty_trash(mode=PRIVATE)
    tombstones = SyncChange.objects.filter(operation=SyncOperation.TOMBSTONE)
    assert sorted(tombstones.values_list("entity_id", flat=True)) == sorted(
        s.pk for s in stories[:2]
    )


@pytest.mark.django_db
def test_a_change_holds_ids_and_revs_only() -> None:
    fields = {f.name for f in SyncChange._meta.concrete_fields}
    assert fields == {
        "id", "entity", "entity_id", "base_rev", "rev", "operation", "created_at", "sent_at",
    }  # fmt: skip
