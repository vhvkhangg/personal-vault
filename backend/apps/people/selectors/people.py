"""Reads for people and relationships (docs/modules/people.md → Slice 1). People go
through `vault.selectors.entry_rows`; relationships through `visible_links`, so a link
shows only when both people do."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db.models import OuterRef, Q, QuerySet, Subquery

from apps.people.models import Person, Relationship, RelationshipKind
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

ENDS = ("person_a", "person_b")


class RelationshipNotFound(vault.NotFoundError):
    """No relationship with this id whose two people are visible and live in this mode."""


@dataclass(frozen=True)
class PersonRef:
    id: UUID
    name: str
    role: str


@dataclass(frozen=True)
class RelationshipView:
    id: UUID
    kind: str
    in_contact: bool
    description: str
    people: tuple[PersonRef, PersonRef]


def list_people(
    *,
    mode: PrivacyMode,
    role: str | None = None,
    country_id: UUID | None = None,
    tag_ids: Sequence[UUID] = (),
    only_nsfw: bool = False,
) -> QuerySet[Person]:
    """Visible live people, newest first, narrowed by the filters that are given."""
    people = Person.objects.order_by("-created_at", "-id")
    if role is not None:
        people = people.filter(role=role)
    if country_id is not None:
        people = people.filter(country_id=country_id)
    return vault.entry_rows(people, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)


def get_person(entry_id: UUID, *, mode: PrivacyMode) -> Person:
    person = vault.entry_rows(Person.objects.filter(pk=entry_id), mode=mode).first()
    if person is None:
        raise vault.EntryNotFound
    return person


def any_seen[M: Entry](entries: QuerySet[M], *, mode: PrivacyMode) -> bool:
    """Whether this mode may see any of these entries, live or in the trash (what a unique
    rule may answer when it hits one of them)."""
    return vault.visible(entries, mode=mode).exists() or vault.in_trash(entries, mode=mode).exists()


def _visible_relationships(*, mode: PrivacyMode) -> QuerySet[Relationship]:
    return vault.visible_links(Relationship.objects.all(), mode=mode, ends=ENDS)


def get_relationship(relationship_id: UUID, *, mode: PrivacyMode) -> Relationship:
    relationship = _visible_relationships(mode=mode).filter(pk=relationship_id).first()
    if relationship is None:
        raise RelationshipNotFound
    return relationship


def _views(
    relationships: Iterable[Relationship], *, mode: PrivacyMode, viewer: UUID | None = None
) -> list[RelationshipView]:
    """Each link with both people's names; sorted by kind, then by the name of the person
    who is not `viewer`."""
    rows = list(relationships)
    ids = {pid for r in rows for pid in (r.person_a_id, r.person_b_id)}
    people = {p.pk: p for p in vault.entry_rows(Person.objects.filter(pk__in=ids), mode=mode)}

    def ref(person: Person) -> PersonRef:
        return PersonRef(person.pk, getattr(person, vault.PRIMARY_NAME, None) or "", person.role)

    views = [
        RelationshipView(
            r.id, r.kind, r.in_contact, r.description,
            (ref(people[r.person_a_id]), ref(people[r.person_b_id])),
        )
        for r in rows
        # An end hidden since `visible_links` read the rows (a write in between) drops it.
        if r.person_a_id in people and r.person_b_id in people
    ]  # fmt: skip
    kinds = list(RelationshipKind.values)

    def key(view: RelationshipView) -> tuple[int, object]:
        other = next((p for p in view.people if p.id != viewer), view.people[1])
        return kinds.index(view.kind), vietnamese_sort_key(other.name)

    return sorted(views, key=key)


def view_relationship(relationship_id: UUID, *, mode: PrivacyMode) -> RelationshipView:
    views = _views([get_relationship(relationship_id, mode=mode)], mode=mode)
    if not views:
        raise RelationshipNotFound
    return views[0]


def list_relationships(
    person_id: UUID, *, mode: PrivacyMode, in_contact: bool | None = None
) -> list[RelationshipView]:
    """The person's links whose both ends are visible and live; a hidden person answers
    like a missing one, so the list is never shown empty for them."""
    person = get_person(person_id, mode=mode)
    links = _visible_relationships(mode=mode).filter(Q(person_a=person) | Q(person_b=person))
    if in_contact is not None:
        links = links.filter(in_contact=in_contact)
    return _views(links, mode=mode, viewer=person.pk)


NAME_A, NAME_B = "pv_name_a", "pv_name_b"  # annotations read by the admin list


def list_relationship_rows(*, mode: PrivacyMode) -> QuerySet[Relationship]:
    """Every visible relationship with both primary names, in one query (admin list)."""

    def name_of(end: str) -> Subquery:
        person = vault.entry_rows(Person.objects.filter(pk=OuterRef(end)), mode=mode)
        return Subquery(person.values(vault.PRIMARY_NAME)[:1])

    rows = _visible_relationships(mode=mode).order_by("kind", "id")
    return rows.annotate(**{NAME_A: name_of("person_a"), NAME_B: name_of("person_b")})
