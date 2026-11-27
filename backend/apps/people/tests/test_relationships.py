"""Relationships between any two people (docs/modules/people.md → Slice 1)."""

import pytest

from apps.people import selectors, services
from apps.people.models import PersonRole, Relationship, RelationshipKind
from apps.people.services import DuplicateRelationship, InvalidRelationship
from apps.people.tests.factories import PRIVATE, T0, link, make_person
from apps.vault import services as vault


@pytest.mark.django_db
def test_any_two_people_can_be_linked_and_both_are_stamped() -> None:
    writer = make_person("Nhà văn", role=PersonRole.CREATOR)
    me = make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME)
    updated = (writer.updated_at, me.updated_at)
    revs = (writer.rev, me.rev)
    relationship = link(writer, me, kind=RelationshipKind.FRIEND, description=" Bạn cũ ")
    assert relationship.person_a_id == min(writer.pk, me.pk)  # one order, smaller id first
    assert (relationship.in_contact, relationship.description) == (True, "Bạn cũ")
    writer.refresh_from_db()
    me.refresh_from_db()
    assert writer.rev != revs[0]
    assert me.rev != revs[1]
    # A new rev for sync, but no new date: the other end may be hidden.
    assert (writer.updated_at, me.updated_at) == updated


@pytest.mark.django_db
def test_bad_links_are_refused() -> None:
    a, b = make_person("A"), make_person("B")
    with pytest.raises(InvalidRelationship):
        link(a, a)
    with pytest.raises(InvalidRelationship):
        link(a, b, kind="enemy")  # type: ignore[arg-type]
    with pytest.raises(InvalidRelationship):
        link(a, b, description="x" * 201)
    link(a, b, kind=RelationshipKind.FRIEND)
    with pytest.raises(DuplicateRelationship):
        link(b, a, kind=RelationshipKind.FRIEND)  # either order is the same link
    link(b, a, kind=RelationshipKind.COLLEAGUE)  # another kind is another link
    assert Relationship.objects.count() == 2


@pytest.mark.django_db
def test_update_and_remove() -> None:
    a, b = make_person("A"), make_person("B")
    relationship = link(a, b)
    changes = {"in_contact": False, "description": "Mất liên lạc"}
    lost = services.update_relationship(relationship.pk, mode=PRIVATE, now=T0, changes=changes)
    assert (lost.in_contact, lost.description) == (False, "Mất liên lạc")
    with pytest.raises(InvalidRelationship):
        services.update_relationship(
            relationship.pk, mode=PRIVATE, now=T0, changes={"person_a": b.pk}
        )
    link(a, b, kind=RelationshipKind.FAMILY)
    with pytest.raises(DuplicateRelationship):
        services.update_relationship(
            relationship.pk, mode=PRIVATE, now=T0, changes={"kind": RelationshipKind.FAMILY}
        )
    services.remove_relationship(relationship.pk, mode=PRIVATE, now=T0)
    assert list(Relationship.objects.values_list("kind", flat=True)) == [RelationshipKind.FAMILY]


@pytest.mark.django_db
def test_a_person_lists_live_links_and_filters_by_contact() -> None:
    me = make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME)
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    old = make_person("Bạn cũ CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    gone = make_person("Đã xóa CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    link(me, friend)
    link(me, old, in_contact=False)
    link(me, gone)
    vault.trash_entry(gone.pk, mode=PRIVATE, now=T0)

    def others(**filters: object) -> set[str]:
        views = selectors.list_relationships(me.pk, mode=PRIVATE, **filters)  # type: ignore[arg-type]
        return {next(p.name for p in v.people if p.id != me.pk) for v in views}

    assert others() == {"Bạn CANARY-PRIVATE", "Bạn cũ CANARY-PRIVATE"}  # trashed end: hidden
    assert others(in_contact=True) == {"Bạn CANARY-PRIVATE"}
    assert others(in_contact=False) == {"Bạn cũ CANARY-PRIVATE"}


@pytest.mark.django_db
def test_update_and_remove_give_both_people_a_new_rev() -> None:
    a, b = make_person("A"), make_person("B")
    relationship = link(a, b)
    for write in (
        lambda: services.update_relationship(
            relationship.pk, mode=PRIVATE, now=T0, changes={"in_contact": False}
        ),
        lambda: services.remove_relationship(relationship.pk, mode=PRIVATE, now=T0),
    ):
        a.refresh_from_db()
        b.refresh_from_db()
        revs = (a.rev, b.rev)
        write()
        a.refresh_from_db()
        b.refresh_from_db()
        assert a.rev != revs[0]
        assert b.rev != revs[1]


@pytest.mark.django_db
def test_links_are_sorted_by_the_other_person() -> None:
    me = make_person("Mai CANARY-PRIVATE", role=PersonRole.ME)
    for name in ("Bình", "An", "Châu"):
        link(me, make_person(name))
    views = selectors.list_relationships(me.pk, mode=PRIVATE)
    others = [next(p.name for p in v.people if p.id != me.pk) for v in views]
    assert others == ["An", "Bình", "Châu"]
