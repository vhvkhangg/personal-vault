"""Reads for people and relationships (docs/modules/people.md → Reads). People go through
`vault.selectors.entry_rows`; relationships through `visible_links`, so a link shows only
when both people do."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db.models import DateField, Exists, OuterRef, Q, QuerySet, Subquery, UUIDField

from apps.people.models import (
    NEWEST_FIRST,
    Account,
    FollowDecision,
    Person,
    Platform,
    Relationship,
    RelationshipKind,
)
from apps.vault import selectors as vault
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
) -> QuerySet[Person]:
    """Visible live people, newest first, narrowed by the filters that are given."""
    people = Person.objects.order_by("-created_at", "-id")
    if role is not None:
        people = people.filter(role=role)
    if country_id is not None:
        people = people.filter(country_id=country_id)
    return vault.entry_rows(people, mode=mode, tag_ids=tag_ids)


def get_person(entry_id: UUID, *, mode: PrivacyMode) -> Person:
    person = vault.entry_rows(Person.objects.filter(pk=entry_id), mode=mode).first()
    if person is None:
        raise vault.EntryNotFound
    return person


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


# --- accounts and platforms (slice 2) ---------------------------------------------------

# Annotations on account rows: the person behind it, only when that person is visible.
ACCOUNT_PERSON, ACCOUNT_PERSON_NAME = "pv_holder", "pv_holder_name"
# Whether the person behind the account is PUBLIC: a row that shows a non-PUBLIC person
# takes its sensitivity (privacy.md → Derived data), e.g. the export's "Riêng tư" mark.
ACCOUNT_PERSON_PUBLIC = "pv_holder_public"


class PlatformNotFound(vault.NotFoundError):
    """No platform with this id that this mode may see."""


def _visible_platforms(*, mode: PrivacyMode) -> QuerySet[Platform]:
    """PRIVATE: every platform. PUBLIC: the seeded ones, and one the owner added only when
    a visible account uses it, because its name alone could say something (as for tags)."""
    if mode is PrivacyMode.PRIVATE:
        return Platform.objects.all()
    used = vault.visible(Account.objects.all(), mode=mode).values("platform_id")
    return Platform.objects.filter(Q(seeded=True) | Q(pk__in=used))


def list_platforms(*, mode: PrivacyMode) -> list[Platform]:
    return sorted(_visible_platforms(mode=mode), key=lambda p: vietnamese_sort_key(p.name))


def get_platform(platform_id: UUID, *, mode: PrivacyMode) -> Platform:
    platform = _visible_platforms(mode=mode).filter(pk=platform_id).first()
    if platform is None:
        raise PlatformNotFound
    return platform


def _with_holder(accounts: QuerySet[Account], *, mode: PrivacyMode) -> QuerySet[Account]:
    # A link between two entries: the person shows only when visible (both-ends rule).
    holder = vault.entry_rows(Person.objects.filter(pk=OuterRef("holder")), mode=mode)
    return accounts.annotate(
        **{
            ACCOUNT_PERSON: Subquery(holder.values("pk")[:1], output_field=UUIDField()),
            ACCOUNT_PERSON_NAME: Subquery(holder.values(vault.PRIMARY_NAME)[:1]),
            ACCOUNT_PERSON_PUBLIC: Exists(
                vault.visible(Person.objects.filter(pk=OuterRef("holder")), mode=PrivacyMode.PUBLIC)
            ),
        }
    )


# Annotations on account rows: the current (newest) follow decision.
ACCOUNT_STATUS, ACCOUNT_DECIDED_ON, ACCOUNT_REASON = "pv_status", "pv_decided_on", "pv_reason"


def _with_decision(accounts: QuerySet[Account], *, mode: PrivacyMode) -> QuerySet[Account]:
    # The account's own child rows, through the child filter too: safe even on rows that
    # were not filtered first.
    decisions = FollowDecision.objects.filter(account=OuterRef("pk")).order_by(*NEWEST_FIRST)
    newest = vault.visible_children(decisions, mode=mode, owner="account")
    return accounts.annotate(
        **{
            ACCOUNT_STATUS: Subquery(newest.values("status")[:1]),
            ACCOUNT_DECIDED_ON: Subquery(newest.values("decided_on")[:1], output_field=DateField()),
            ACCOUNT_REASON: Subquery(newest.values("reason")[:1]),
        }
    )


def list_accounts(
    *,
    mode: PrivacyMode,
    platform_id: UUID | None = None,
    person_id: UUID | None = None,
    status: str | None = None,
    tag_ids: Sequence[UUID] = (),
) -> QuerySet[Account]:
    """Visible live accounts, newest first, narrowed by the filters that are given; a
    hidden person as a filter answers like an unknown one (no accounts)."""
    accounts = Account.objects.select_related("platform").order_by("-created_at", "-id")
    if platform_id is not None:
        accounts = accounts.filter(platform_id=platform_id)
    if person_id is not None:
        seen = vault.visible(Person.objects.filter(pk=person_id), mode=mode).values("pk")
        accounts = accounts.filter(holder__in=seen)
    rows = _with_decision(
        _with_holder(vault.entry_rows(accounts, mode=mode, tag_ids=tag_ids), mode=mode), mode=mode
    )
    if status is not None:
        rows = rows.filter(**{ACCOUNT_STATUS: status})  # by the current decision
    return rows


def get_account(entry_id: UUID, *, mode: PrivacyMode) -> Account:
    account = list_accounts(mode=mode).filter(pk=entry_id).first()
    if account is None:
        raise vault.EntryNotFound
    return account


def list_person_accounts(person_id: UUID, *, mode: PrivacyMode) -> QuerySet[Account]:
    """A person's visible accounts; a hidden person answers like a missing one."""
    person = get_person(person_id, mode=mode)
    return list_accounts(mode=mode, person_id=person.pk)


def any_seen(accounts: QuerySet[Account], *, mode: PrivacyMode) -> bool:
    """Whether this mode may see any of these accounts, live or in the trash (for the
    identity clash answer)."""
    return (
        vault.visible(accounts, mode=mode).exists() or vault.in_trash(accounts, mode=mode).exists()
    )


# --- follow decisions (slice 3) ---------------------------------------------------------


class DecisionNotFound(vault.NotFoundError):
    """No decision with this id whose account is visible and live in this mode."""


def list_decisions(account_id: UUID, *, mode: PrivacyMode) -> QuerySet[FollowDecision]:
    """An account's history, newest first; a hidden or trashed account answers like a
    missing one, so its history is never shown as empty."""
    account = get_account(account_id, mode=mode)
    decisions = FollowDecision.objects.filter(account=account).order_by(*NEWEST_FIRST)
    return vault.visible_children(decisions, mode=mode, owner="account")


DECISION_ACCOUNT_NAME = "pv_account_name"  # annotation read by the admin list


def list_decision_rows(*, mode: PrivacyMode) -> QuerySet[FollowDecision]:
    """Every visible decision with its account's primary name, in one query (admin)."""
    account = vault.entry_rows(Account.objects.filter(pk=OuterRef("account")), mode=mode)
    decisions = vault.visible_children(FollowDecision.objects.all(), mode=mode, owner="account")
    return decisions.annotate(
        **{DECISION_ACCOUNT_NAME: Subquery(account.values(vault.PRIMARY_NAME)[:1])}
    ).order_by(*NEWEST_FIRST)


def get_decision(decision_id: UUID, *, mode: PrivacyMode) -> FollowDecision:
    decision = vault.visible_children(
        FollowDecision.objects.filter(pk=decision_id), mode=mode, owner="account"
    ).first()
    if decision is None:
        raise DecisionNotFound
    return decision
