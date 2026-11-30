"""Reads for credits (docs/modules/people.md → Slice 5). A credit links a work and a
person: it shows only when both are visible and live (`visible_links`), so a hidden end
leaves no name, count or placeholder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from django.db.models import Count, IntegerField, Max, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce

from apps.people.models import CREDIT_ROLES, Credit, CreditRole, Person
from apps.people.selectors.people import PersonRef, get_person
from apps.vault import selectors as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode

CREDIT_ENDS = ("work", "person")
ROLE_ORDER = {role: index for index, role in enumerate(CreditRole.values)}
ROLE_LABELS: dict[str, str] = dict(CreditRole.choices)


class CreditNotFound(vault.NotFoundError):
    """No credit with this id whose work and person are visible and live in this mode."""


@dataclass(frozen=True)
class WorkRef:
    id: UUID
    kind: str
    name: str


@dataclass(frozen=True)
class CreditView:
    id: UUID
    role: str
    character: str
    # The rank among the work's credits this mode sees (1, 2, 3…), never the stored
    # number: a gap there would tell PUBLIC mode a hidden credit sits before this one.
    position: int
    work: WorkRef
    person: PersonRef
    # Whether the person is PUBLIC: a row that names a non-PUBLIC person takes its
    # sensitivity (privacy.md → Derived data), e.g. the export's "Riêng tư" mark.
    person_public: bool


def get_work(work_id: UUID, *, mode: PrivacyMode) -> Entry:
    """A visible live entry that credits may point to; any other is "not found"."""
    work = vault.get_entry(work_id, mode=mode)
    if work.kind not in CREDIT_ROLES:
        raise vault.EntryNotFound
    return work


def _visible_credits(*, mode: PrivacyMode) -> QuerySet[Credit]:
    return vault.visible_links(Credit.objects.all(), mode=mode, ends=CREDIT_ENDS)


def get_credit(credit_id: UUID, *, mode: PrivacyMode) -> Credit:
    found = _visible_credits(mode=mode).filter(pk=credit_id).first()
    if found is None:
        raise CreditNotFound
    return found


def next_position(work_id: UUID, *, mode: PrivacyMode) -> int:
    """After the last credit this mode sees: counting hidden ones would leave a gap that
    tells PUBLIC mode they exist."""
    last = _visible_credits(mode=mode).filter(work_id=work_id).aggregate(n=Max("position"))["n"]
    return 1 if last is None else last + 1


RANK = "pv_rank"


def _ranked(credits: QuerySet[Credit], *, mode: PrivacyMode) -> QuerySet[Credit]:
    """Each credit's rank among the work's credits this mode sees, in the owner's order
    (stored position, then id)."""
    before = Q(position__lt=OuterRef("position")) | Q(
        position=OuterRef("position"), id__lt=OuterRef("id")
    )
    earlier = (
        _visible_credits(mode=mode)
        .filter(before, work=OuterRef("work"))
        .order_by()
        .values("work")
        .annotate(n=Count("pk"))
        .values("n")
    )
    return credits.annotate(
        **{RANK: Coalesce(Subquery(earlier, output_field=IntegerField()), 0) + 1}
    )


def credits_in_order(work_id: UUID, *, mode: PrivacyMode) -> list[Credit]:
    """A work's credits this mode sees, in the owner's order (what ranks count)."""
    return list(_visible_credits(mode=mode).filter(work_id=work_id).order_by("position", "id"))


def rank_of(credit_id: UUID, *, mode: PrivacyMode) -> int:
    found = _ranked(_visible_credits(mode=mode).filter(pk=credit_id), mode=mode).first()
    if found is None:
        raise CreditNotFound
    rank: int = getattr(found, RANK)
    return rank


def _views(credits: QuerySet[Credit], *, mode: PrivacyMode) -> list[CreditView]:
    rows = list(_ranked(credits, mode=mode))
    people = {
        p.pk: p
        for p in vault.entry_rows(
            Person.objects.filter(pk__in={c.person_id for c in rows}), mode=mode
        )
    }
    works = {
        w.pk: w
        for w in vault.entry_rows(Entry.objects.filter(pk__in={c.work_id for c in rows}), mode=mode)
    }

    public = set(
        vault.visible(
            Person.objects.filter(pk__in=list(people)), mode=PrivacyMode.PUBLIC
        ).values_list("pk", flat=True)
    )

    def name(entry: Entry) -> str:
        return getattr(entry, vault.PRIMARY_NAME, None) or ""

    return [
        CreditView(
            c.id, c.role, c.character, getattr(c, RANK),
            WorkRef(c.work_id, works[c.work_id].kind, name(works[c.work_id])),
            PersonRef(c.person_id, name(people[c.person_id]), people[c.person_id].role),
            c.person_id in public,
        )
        for c in rows
        # An end hidden since `visible_links` read the rows (a write in between) drops it.
        if c.work_id in works and c.person_id in people
    ]  # fmt: skip


def view_credit(credit_id: UUID, *, mode: PrivacyMode) -> CreditView:
    views = _views(_visible_credits(mode=mode).filter(pk=credit_id), mode=mode)
    if not views:
        raise CreditNotFound
    return views[0]


def list_credits(work_id: UUID, *, mode: PrivacyMode) -> list[CreditView]:
    """A work's visible credits by role, then in the owner's order; a hidden work answers
    like a missing one."""
    work = get_work(work_id, mode=mode)
    views = _views(_visible_credits(mode=mode).filter(work=work), mode=mode)
    return sorted(views, key=lambda v: (ROLE_ORDER[v.role], v.position, v.id))


def credits_by_work(works: QuerySet[Any], *, mode: PrivacyMode) -> dict[UUID, list[CreditView]]:
    """The visible credits of these (already visible) works, each list by role, then in
    the owner's order: one query for a whole export."""
    rows = _visible_credits(mode=mode).filter(work__in=works.values("pk"))
    found: dict[UUID, list[CreditView]] = {}
    views = _views(rows, mode=mode)
    for view in sorted(views, key=lambda v: (ROLE_ORDER[v.role], v.position, v.id)):
        found.setdefault(view.work.id, []).append(view)
    return found


def list_person_works(person_id: UUID, *, mode: PrivacyMode) -> list[CreditView]:
    """A person's visible credits, newest work first; a hidden person answers like a
    missing one."""
    person = get_person(person_id, mode=mode)
    views = _views(_visible_credits(mode=mode).filter(person=person), mode=mode)
    views.sort(key=lambda v: ROLE_ORDER[v.role])
    return sorted(views, key=lambda v: v.work.id, reverse=True)  # UUIDv7: newest first


def credited_work_ids(person_id: UUID, *, mode: PrivacyMode) -> QuerySet[Credit, Any]:
    """The works a person is credited in, for a list filter (`work_id` values); a hidden
    person credits nothing."""
    return _visible_credits(mode=mode).filter(person_id=person_id).values("work_id")


CREDIT_WORK_NAME, CREDIT_PERSON_NAME = "pv_work_name", "pv_person_name"  # admin list
CREDIT_WORK_KIND = "pv_work_kind"  # the admin form checks the role against it


def list_works(*, mode: PrivacyMode) -> QuerySet[Entry]:
    """The stories and films this mode sees, newest first: what a credit may point to."""
    works = Entry.objects.filter(kind__in=list(CREDIT_ROLES)).order_by("-created_at", "-id")
    return vault.entry_rows(works, mode=mode)


def list_credit_rows(*, mode: PrivacyMode) -> QuerySet[Credit]:
    """Every visible credit with both primary names, in one query (admin list)."""
    work = vault.entry_rows(Entry.objects.filter(pk=OuterRef("work")), mode=mode)
    person = vault.entry_rows(Person.objects.filter(pk=OuterRef("person")), mode=mode)
    return (
        _ranked(_visible_credits(mode=mode), mode=mode)
        .annotate(
            **{
                CREDIT_WORK_NAME: Subquery(work.values(vault.PRIMARY_NAME)[:1]),
                CREDIT_PERSON_NAME: Subquery(person.values(vault.PRIMARY_NAME)[:1]),
                CREDIT_WORK_KIND: Subquery(work.values("kind")[:1]),
            }
        )
        .order_by("-work_id", "role", "position", "id")
    )
