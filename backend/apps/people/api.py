"""People and relationships API (docs/modules/people.md → API). Names, tags, rating,
sensitivity and the trash use the vault endpoints."""

# No `from __future__ import annotations`: ninja builds query-parameter models from the
# real types.
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.people import selectors, services
from apps.people.models import Account, FollowDecision, FollowStatus, Person, PersonRole, Platform
from apps.people.schemas import (
    AccountIn,
    AccountOut,
    AccountPatch,
    CheckIn,
    CheckOut,
    CreditIn,
    CreditOut,
    CreditPatch,
    DecisionIn,
    DecisionOut,
    DecisionPatch,
    PersonIn,
    PersonOut,
    PersonPatch,
    PlatformIn,
    PlatformOut,
    RelationshipIn,
    RelationshipOut,
    RelationshipPatch,
)
from apps.people.selectors import CheckResult, CreditView, RelationshipView
from apps.vault import services as vault
from apps.vault.schemas import MAX_TAG_FILTER, ErrorOut
from shared.privacy import request_mode

router = Router(tags=["people"])
relationships_router = Router(tags=["people"])


@router.get("", response=list[PersonOut], summary="People visible in this mode")
@paginate(LimitOffsetPagination)
def list_people(
    request: HttpRequest,
    role: PersonRole | None = None,
    country: UUID | None = None,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> QuerySet[Person]:
    return selectors.list_people(
        mode=request_mode(request), role=role, country_id=country, tag_ids=tags
    )


@router.post("", response={201: PersonOut, 400: ErrorOut}, summary="Add a person")
def create_person(request: HttpRequest, payload: PersonIn) -> Status[Person]:
    person = services.create_person(
        mode=request_mode(request),
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        role=payload.role,
        nsfw=payload.nsfw,
        sensitivity_override=payload.sensitivity_override,
        details=services.PersonDetails(
            country_id=payload.country,
            gender=payload.gender or "",
            birth_year=payload.birth_year,
            birth_month=payload.birth_month,
            birth_day=payload.birth_day,
            height_cm=payload.height_cm,
            weight_kg=payload.weight_kg,
            note=payload.note,
        ),
    )
    return Status(201, person)


@router.get("/{entry_id}", response={200: PersonOut, 404: ErrorOut}, summary="One person")
def get_person(request: HttpRequest, entry_id: UUID) -> Person:
    return selectors.get_person(entry_id, mode=request_mode(request))


@router.patch(
    "/{entry_id}", response={200: PersonOut, 400: ErrorOut, 404: ErrorOut}, summary="Change"
)
def update_person(request: HttpRequest, entry_id: UUID, payload: PersonPatch) -> Person:
    changes = payload.dict(exclude_unset=True)
    if "gender" in changes and changes["gender"] is None:
        changes["gender"] = ""  # null clears it
    return services.update_person(
        entry_id, mode=request_mode(request), now=vault.clock.now(), changes=changes
    )


@router.get(
    "/{entry_id}/relationships",
    response={200: list[RelationshipOut], 404: ErrorOut},
    summary="The person's visible relationships",
)
def list_relationships(
    request: HttpRequest, entry_id: UUID, in_contact: bool | None = None
) -> list[RelationshipView]:
    return selectors.list_relationships(entry_id, mode=request_mode(request), in_contact=in_contact)


@router.post(
    "/{entry_id}/relationships",
    response={201: RelationshipOut, 400: ErrorOut, 404: ErrorOut},
    summary="Link this person to another",
)
def add_relationship(
    request: HttpRequest, entry_id: UUID, payload: RelationshipIn
) -> Status[RelationshipView]:
    mode = request_mode(request)
    relationship = services.add_relationship(
        entry_id,
        mode=mode,
        other_id=payload.other,
        kind=payload.kind,
        in_contact=payload.in_contact,
        description=payload.description,
    )
    return Status(201, selectors.view_relationship(relationship.pk, mode=mode))


@relationships_router.patch(
    "/{relationship_id}",
    response={200: RelationshipOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change a relationship",
)
def update_relationship(
    request: HttpRequest, relationship_id: UUID, payload: RelationshipPatch
) -> RelationshipView:
    mode = request_mode(request)
    relationship = services.update_relationship(
        relationship_id, mode=mode, changes=payload.dict(exclude_unset=True)
    )
    return selectors.view_relationship(relationship.pk, mode=mode)


@relationships_router.delete(
    "/{relationship_id}", response={204: None, 404: ErrorOut}, summary="Remove a relationship"
)
def remove_relationship(request: HttpRequest, relationship_id: UUID) -> Status[None]:
    services.remove_relationship(
        relationship_id,
        mode=request_mode(request),
    )
    return Status(204, None)


# --- accounts and platforms (slice 2) ----------------------------------------------------

accounts_router = Router(tags=["people"])
platforms_router = Router(tags=["people"])


@accounts_router.get("", response=list[AccountOut], summary="Accounts visible in this mode")
@paginate(LimitOffsetPagination)
def list_accounts(
    request: HttpRequest,
    platform: UUID | None = None,
    person: UUID | None = None,
    status: FollowStatus | None = None,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> QuerySet[Account]:
    return selectors.list_accounts(
        mode=request_mode(request),
        platform_id=platform,
        person_id=person,
        status=status,
        tag_ids=tags,
    )


@accounts_router.post("", response={201: AccountOut, 400: ErrorOut, 404: ErrorOut}, summary="Add")
def create_account(request: HttpRequest, payload: AccountIn) -> Status[Account]:
    account = services.create_account(
        mode=request_mode(request),
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        platform_id=payload.platform,
        identity=services.AccountIdentity(
            handle=payload.handle, external_id=payload.external_id, url=payload.url
        ),
        person_id=payload.person,
        note=payload.note,
        nsfw=payload.nsfw,
        sensitivity_override=payload.sensitivity_override,
        decision=None
        if payload.decision is None
        else services.DecisionData(**payload.decision.dict()),
    )
    return Status(201, account)


@accounts_router.post(
    "/check", response={200: CheckOut, 404: ErrorOut}, summary="Is this account already here?"
)
def check_account(request: HttpRequest, payload: CheckIn) -> CheckResult:
    # POST so the pasted text never appears in a URL, browser history or server log.
    return selectors.check_account(
        payload.text, mode=request_mode(request), platform_id=payload.platform
    )


@accounts_router.get("/{entry_id}", response={200: AccountOut, 404: ErrorOut}, summary="One")
def get_account(request: HttpRequest, entry_id: UUID) -> Account:
    return selectors.get_account(entry_id, mode=request_mode(request))


@accounts_router.patch(
    "/{entry_id}", response={200: AccountOut, 400: ErrorOut, 404: ErrorOut}, summary="Change"
)
def update_account(request: HttpRequest, entry_id: UUID, payload: AccountPatch) -> Account:
    return services.update_account(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.dict(exclude_unset=True),
    )


@router.get(
    "/{entry_id}/accounts",
    response={200: list[AccountOut], 404: ErrorOut},
    summary="The person's visible accounts",
)
def list_person_accounts(request: HttpRequest, entry_id: UUID) -> QuerySet[Account]:
    return selectors.list_person_accounts(entry_id, mode=request_mode(request))


@platforms_router.get("", response=list[PlatformOut], summary="Platforms this mode may see")
def list_platforms(request: HttpRequest) -> list[Platform]:
    return selectors.list_platforms(mode=request_mode(request))


@platforms_router.post("", response={201: PlatformOut, 400: ErrorOut}, summary="Add (PRIVATE)")
def create_platform(request: HttpRequest, payload: PlatformIn) -> Status[Platform]:
    return Status(201, services.create_platform(mode=request_mode(request), name=payload.name))


@platforms_router.patch(
    "/{platform_id}",
    response={200: PlatformOut, 400: ErrorOut, 404: ErrorOut},
    summary="Rename (PRIVATE)",
)
def rename_platform(request: HttpRequest, platform_id: UUID, payload: PlatformIn) -> Platform:
    return services.rename_platform(platform_id, mode=request_mode(request), name=payload.name)


# --- follow decisions (slice 3) -----------------------------------------------------------

decisions_router = Router(tags=["people"])


@accounts_router.get(
    "/{entry_id}/decisions",
    response={200: list[DecisionOut], 404: ErrorOut},
    summary="The account's follow decisions, newest first",
)
def list_decisions(request: HttpRequest, entry_id: UUID) -> QuerySet[FollowDecision]:
    return selectors.list_decisions(entry_id, mode=request_mode(request))


@accounts_router.post(
    "/{entry_id}/decisions",
    response={201: DecisionOut, 400: ErrorOut, 404: ErrorOut},
    summary="Record a follow decision",
)
def add_decision(
    request: HttpRequest, entry_id: UUID, payload: DecisionIn
) -> Status[FollowDecision]:
    decision = services.add_decision(
        entry_id, mode=request_mode(request), now=vault.clock.now(), **payload.dict()
    )
    return Status(201, decision)


@decisions_router.patch(
    "/{decision_id}",
    response={200: DecisionOut, 400: ErrorOut, 404: ErrorOut},
    summary="Fix a follow decision",
)
def update_decision(
    request: HttpRequest, decision_id: UUID, payload: DecisionPatch
) -> FollowDecision:
    return services.update_decision(
        decision_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.dict(exclude_unset=True),
    )


@decisions_router.delete(
    "/{decision_id}", response={204: None, 404: ErrorOut}, summary="Remove a follow decision"
)
def remove_decision(request: HttpRequest, decision_id: UUID) -> Status[None]:
    services.remove_decision(decision_id, mode=request_mode(request), now=vault.clock.now())
    return Status(204, None)


# --- credits (slice 5) ------------------------------------------------------------------

works_router = Router(tags=["people"])
credits_router = Router(tags=["people"])


@works_router.get(
    "/{work_id}/credits",
    response={200: list[CreditOut], 404: ErrorOut},
    summary="A story's or film's visible credits",
)
def list_credits(request: HttpRequest, work_id: UUID) -> list[CreditView]:
    return selectors.list_credits(work_id, mode=request_mode(request))


@works_router.post(
    "/{work_id}/credits",
    response={201: CreditOut, 400: ErrorOut, 404: ErrorOut},
    summary="Credit a person in a story or film",
)
def add_credit(request: HttpRequest, work_id: UUID, payload: CreditIn) -> Status[CreditView]:
    mode = request_mode(request)
    credit = services.add_credit(
        work_id,
        mode=mode,
        person_id=payload.person,
        role=payload.role,
        character=payload.character,
        position=payload.position,
    )
    return Status(201, selectors.view_credit(credit.pk, mode=mode))


@credits_router.patch(
    "/{credit_id}",
    response={200: CreditOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change a credit",
)
def update_credit(request: HttpRequest, credit_id: UUID, payload: CreditPatch) -> CreditView:
    mode = request_mode(request)
    credit = services.update_credit(credit_id, mode=mode, changes=payload.dict(exclude_unset=True))
    return selectors.view_credit(credit.pk, mode=mode)


@credits_router.delete(
    "/{credit_id}", response={204: None, 404: ErrorOut}, summary="Remove a credit"
)
def remove_credit(request: HttpRequest, credit_id: UUID) -> Status[None]:
    services.remove_credit(credit_id, mode=request_mode(request))
    return Status(204, None)


@router.get(
    "/{entry_id}/works",
    response={200: list[CreditOut], 404: ErrorOut},
    summary="The person's visible works with their roles",
)
def list_person_works(request: HttpRequest, entry_id: UUID) -> list[CreditView]:
    return selectors.list_person_works(entry_id, mode=request_mode(request))
