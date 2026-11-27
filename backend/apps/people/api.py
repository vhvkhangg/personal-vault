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
from apps.people.models import Person, PersonRole
from apps.people.schemas import (
    PersonIn,
    PersonOut,
    PersonPatch,
    RelationshipIn,
    RelationshipOut,
    RelationshipPatch,
)
from apps.people.selectors import RelationshipView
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
    values = payload.dict()
    person = services.create_person(
        mode=request_mode(request),
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        role=payload.role,
        nsfw=payload.nsfw,
        details=services.PersonDetails(
            country_id=payload.country,
            gender=values["gender"] or "",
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
        now=vault.clock.now(),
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
        relationship_id, mode=mode, now=vault.clock.now(), changes=payload.dict(exclude_unset=True)
    )
    return selectors.view_relationship(relationship.pk, mode=mode)


@relationships_router.delete(
    "/{relationship_id}", response={204: None, 404: ErrorOut}, summary="Remove a relationship"
)
def remove_relationship(request: HttpRequest, relationship_id: UUID) -> Status[None]:
    services.remove_relationship(relationship_id, mode=request_mode(request), now=vault.clock.now())
    return Status(204, None)
