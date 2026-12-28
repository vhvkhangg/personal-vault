"""Reads for people and their relationships with the owner (docs/modules/people.md → Slice 1).

People go through `vault.selectors.entry_rows`; their relationships are child rows loaded
with one extra query through `vault.selectors.visible_children(owner="person")`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db.models import Prefetch, QuerySet

from apps.people.models import Person, PersonRelationship, PersonRole, RelationshipKind
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode

RELATIONSHIPS_ATTR = "pv_relationships"  # prefetched by `list_people` and `get_person`


@dataclass(frozen=True)
class PersonRef:
    id: UUID
    name: str
    role: str


def _with_relationships(people: QuerySet[Person], *, mode: PrivacyMode) -> QuerySet[Person]:
    rows = vault.visible_children(PersonRelationship.objects.all(), mode=mode, owner="person")
    return people.prefetch_related(
        Prefetch("relationships", queryset=rows, to_attr=RELATIONSHIPS_ATTR)
    )


def relationship_kinds(person: Person) -> list[RelationshipKind]:
    """The person's relationships in enum order; [STRANGER] for none, [] for "Chính tôi".
    Reads only the rows already loaded by `list_people` / `get_person`."""
    if person.role == PersonRole.ME:
        return []
    rows: Sequence[PersonRelationship] = getattr(person, RELATIONSHIPS_ATTR)
    stored = {row.kind for row in rows if row.kind != RelationshipKind.STRANGER}
    if not stored:
        return [RelationshipKind.STRANGER]
    return [kind for kind in RelationshipKind if kind in stored]


def relationship_text(person: Person) -> str:
    """The owner's labels joined by ", "; empty for "Chính tôi"."""
    return ", ".join(kind.label for kind in relationship_kinds(person))


def list_people(
    *,
    mode: PrivacyMode,
    role: str | None = None,
    relationship: str | None = None,
    lost_contact: bool | None = None,
    country_id: UUID | None = None,
    tag_ids: Sequence[UUID] = (),
    only_nsfw: bool = False,
) -> QuerySet[Person]:
    """Visible live people, newest first, narrowed by the filters that are given."""
    people = Person.objects.order_by("-created_at", "-id")
    if role is not None:
        people = people.filter(role=role)
    if relationship is not None:
        linked = vault.visible_children(PersonRelationship.objects.all(), mode=mode, owner="person")
        if relationship == RelationshipKind.STRANGER:
            people = people.exclude(role=PersonRole.ME).exclude(pk__in=linked.values("person_id"))
        else:
            people = people.filter(pk__in=linked.filter(kind=relationship).values("person_id"))
    if lost_contact is not None:
        people = people.filter(lost_contact=lost_contact)
    if country_id is not None:
        people = people.filter(country_id=country_id)
    shown = vault.entry_rows(people, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)
    return _with_relationships(shown, mode=mode)


def get_person(entry_id: UUID, *, mode: PrivacyMode) -> Person:
    person = list_people(mode=mode).filter(pk=entry_id).first()
    if person is None:
        raise vault.EntryNotFound
    return person


def any_seen[M: Entry](entries: QuerySet[M], *, mode: PrivacyMode) -> bool:
    """Whether this mode may see any of these entries, live or in the trash (what a unique
    rule may answer when it hits one of them)."""
    return vault.visible(entries, mode=mode).exists() or vault.in_trash(entries, mode=mode).exists()
