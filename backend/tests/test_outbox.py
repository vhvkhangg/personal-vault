"""The outbox: every write records one change of the right record, in the writer's
transaction (docs/modules/sync.md → Slice 1)."""

from __future__ import annotations

import itertools
from decimal import Decimal
from uuid import UUID

import pytest

from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import T0, make_fiction
from apps.people.models import CreditRole, Platform
from apps.people.services import (
    add_credit,
    create_platform,
    remove_credit,
    rename_platform,
    update_credit,
    update_person,
)
from apps.people.tests.factories import make_person
from apps.vault import services as vault
from apps.vault.models import Country, Entry, NameLanguage, SyncChange, SyncOperation
from apps.vault.selectors import ReferenceList
from shared.ids import SEED_REV
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind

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
    update_fiction(
        story.pk,
        mode=PRIVATE,
        now=T0,
        changes={"progress": Place(0, PlaceKind.CHAPTER, Decimal("2"))},
    )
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
def test_insert_record_uses_deterministic_rev_only_when_outbox_has_no_history() -> None:
    from apps.finance.models import Category, CategoryFlow
    from shared.ids import new_id, next_rev

    cat_id = new_id()
    given_rev = next_rev(cat_id, "first")
    cat = Category(id=cat_id, name="Thử rev", normalized="thu rev", flow=CategoryFlow.EXPENSE)
    vault.insert_record(cat, rev=given_rev)
    assert cat.rev == given_rev
    assert changes_of(cat_id) == [("finance.category", None, given_rev, SyncOperation.UPSERT)]

    # If the row is deleted and recreated under the same id, the outbox already knows that id
    # so `insert_record` must mint a fresh rev rather than reusing the old one.
    vault.delete_record(cat)
    recreated = Category(id=cat_id, name="Thử rev", normalized="thu rev", flow=CategoryFlow.EXPENSE)
    vault.insert_record(recreated, rev=given_rev)
    assert recreated.rev != given_rev
    assert changes_of(cat_id)[-1] == ("finance.category", None, recreated.rev, SyncOperation.UPSERT)


@pytest.mark.django_db
def test_insert_record_mints_fresh_rev_when_id_was_previously_received() -> None:
    from apps.finance.models import Category, CategoryFlow
    from apps.sync.models import AppliedChange
    from shared.ids import new_id, next_rev

    cat_id = new_id()
    given_rev = next_rev(cat_id, "first")
    AppliedChange.objects.create(
        machine="peer",
        sequence=1,
        entity="finance.category",
        entity_id=cat_id,
        revs=[str(given_rev)],
    )
    cat = Category(id=cat_id, name="Nhận trước", normalized="nhan truoc", flow=CategoryFlow.EXPENSE)
    vault.insert_record(cat, rev=given_rev)
    assert cat.rev != given_rev
    assert changes_of(cat_id) == [("finance.category", None, cat.rev, SyncOperation.UPSERT)]


@pytest.mark.django_db
@pytest.mark.parametrize("closed", [False, True])
def test_insert_record_mints_fresh_rev_when_id_has_open_or_closed_conflict(closed: bool) -> None:
    from apps.finance.models import Category, CategoryFlow
    from apps.sync.models import Conflict, ConflictClosed, ConflictKind
    from shared.ids import new_id, next_rev

    cat_id = new_id()
    given_rev = next_rev(cat_id, "first")
    Conflict.objects.create(
        entity="finance.category",
        entity_id=cat_id,
        kind=ConflictKind.NEVER_HERE,
        machine="peer",
        sequence=1,
        incoming="{}",
        detected_at=T0,
        closed_at=T0 if closed else None,
        closed_how=ConflictClosed.KEPT_HERE if closed else "",
    )
    cat = Category(
        id=cat_id, name="Xung đột cũ", normalized="xung dot cu", flow=CategoryFlow.EXPENSE
    )
    vault.insert_record(cat, rev=given_rev)
    assert cat.rev != given_rev
    assert changes_of(cat_id) == [("finance.category", None, cat.rev, SyncOperation.UPSERT)]


@pytest.mark.django_db
def test_a_change_holds_ids_and_revs_only() -> None:
    fields = {f.name for f in SyncChange._meta.concrete_fields}
    assert fields == {
        "id", "entity", "entity_id", "base_rev", "rev", "operation", "created_at", "sent_at",
        "bundle", "took",
    }  # fmt: skip


# --- records that are not entries ------------------------------------------------------


@pytest.mark.django_db
def test_tag_groups_and_tags_record_their_own_changes() -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    vault.update_group(group.pk, mode=PRIVATE, name="Nhóm đổi", single_choice=False, position=9)
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag thử")
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag đổi")
    story = make_fiction()
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=T0)
    before = len(changes_of(story.pk))
    vault.delete_tag(tag.pk, mode=PRIVATE)
    vault.delete_group(group.pk, mode=PRIVATE)
    assert [(e, op) for e, _, _, op in changes_of(group.pk)] == [
        ("vault.taggroup", "upsert"), ("vault.taggroup", "upsert"),
        ("vault.taggroup", "tombstone"),
    ]  # fmt: skip
    assert [op for *_, op in changes_of(tag.pk)] == ["upsert", "upsert", "tombstone"]
    assert_chain(group.pk)
    assert_chain(tag.pk)
    assert (
        len(changes_of(story.pk)) == before
    )  # the entry lost the tag by cascade without a new rev


@pytest.mark.django_db
def test_an_edit_of_a_seeded_row_starts_from_the_seed_rev() -> None:
    vietnam = Country.objects.get(code="VN")
    assert vietnam.rev == SEED_REV
    vault.rename_reference(
        ReferenceList.COUNTRY,
        vietnam.pk,
        mode=PRIVATE,
        name_vi="Việt Nam (đổi)",
        name_en="Viet Nam (renamed)",
    )
    vault.set_reference_common(
        ReferenceList.COUNTRY, vietnam.pk, mode=PRIVATE, common=not vietnam.common
    )
    rows = changes_of(vietnam.pk)
    assert rows[0][:2] == ("vault.country", SEED_REV)
    assert rows[1][1] == rows[0][2]


@pytest.mark.django_db
def test_platforms_record_their_own_changes() -> None:
    added = create_platform(name="Nền tảng thử")
    rename_platform(added.pk, mode=PRIVATE, name="Nền tảng đổi")
    tiktok = Platform.objects.get(name="TikTok")
    rename_platform(tiktok.pk, mode=PRIVATE, name="TikTok VN")
    assert [b is None for _, b, _, _ in changes_of(added.pk)] == [True, False]
    assert changes_of(tiktok.pk)[0][1] == SEED_REV


@pytest.mark.django_db
def test_links_record_themselves_and_leave_their_ends_alone() -> None:
    a = make_person("A")
    story = make_fiction()
    ends = {e.pk: e.rev for e in Entry.objects.filter(pk__in=[a.pk, story.pk])}
    counts = {pk: len(changes_of(pk)) for pk in ends}
    credit = add_credit(story.pk, mode=PRIVATE, person_id=a.pk, role=CreditRole.AUTHOR)
    update_credit(credit.pk, mode=PRIVATE, changes={"role": CreditRole.ARTIST})
    remove_credit(credit.pk, mode=PRIVATE)
    assert [e for e, *_ in changes_of(credit.pk)] == ["people.credit"] * 3
    assert [op for *_, op in changes_of(credit.pk)] == ["upsert", "upsert", "tombstone"]
    assert_chain(credit.pk)
    # The ends did not change: no new rev, no change of theirs (no false conflict).
    assert {e.pk: e.rev for e in Entry.objects.filter(pk__in=ends)} == ends
    assert {pk: len(changes_of(pk)) for pk in ends} == counts

    # A person's own relationships are child rows and stamp the person once.
    before = len(changes_of(a.pk))
    updated = update_person(
        a.pk,
        mode=PRIVATE,
        now=T0,
        changes={"relationships": ["friend", "colleague"], "relationship_note": "Bạn"},
    )
    assert len(changes_of(a.pk)) == before + 1
    assert_chain(a.pk)
    for row_id in updated.relationships.values_list("pk", flat=True):
        assert SyncChange.objects.filter(entity_id=row_id).count() == 0


@pytest.mark.django_db
def test_a_move_records_every_credit_it_renumbers() -> None:
    story = make_fiction()
    credits = [
        add_credit(story.pk, mode=PRIVATE, person_id=make_person(f"P{n}").pk, role="author")
        for n in range(3)
    ]
    update_credit(credits[2].pk, mode=PRIVATE, changes={"position": 1})  # all three move
    for credit in credits:
        assert len(changes_of(credit.pk)) == 2
        assert_chain(credit.pk)


@pytest.mark.django_db
def test_saving_unchanged_values_records_nothing_and_keeps_the_seed_rev() -> None:
    vietnam = Country.objects.get(code="VN")
    tiktok = Platform.objects.get(name="TikTok")
    group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag thử")
    count = SyncChange.objects.count()
    vault.rename_reference(
        ReferenceList.COUNTRY, vietnam.pk, mode=PRIVATE, name_vi=vietnam.name_vi,
        name_en=vietnam.name_en,
    )  # fmt: skip
    vault.set_reference_common(
        ReferenceList.COUNTRY, vietnam.pk, mode=PRIVATE, common=vietnam.common
    )
    rename_platform(tiktok.pk, mode=PRIVATE, name="TikTok")
    vault.update_group(
        group.pk, mode=PRIVATE, name=group.name, single_choice=group.single_choice,
        position=group.position,
    )  # fmt: skip
    vault.rename_tag(tag.pk, mode=PRIVATE, name=tag.name)
    # Both machines saving an untouched seeded row would otherwise conflict.
    assert SyncChange.objects.count() == count
    assert Country.objects.get(pk=vietnam.pk).rev == SEED_REV
    assert Platform.objects.get(pk=tiktok.pk).rev == SEED_REV
