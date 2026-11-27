"""Test helpers for `people`. Synthetic data only; they call the services."""

from __future__ import annotations

from datetime import UTC, datetime

from apps.people import services
from apps.people.models import Person, PersonRole, Relationship, RelationshipKind
from apps.vault.models import NameLanguage
from apps.vault.services import NewName
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE


def make_person(
    name: str = "Người thử",
    *,
    role: PersonRole = PersonRole.CREATOR,
    details: services.PersonDetails | None = None,
    nsfw: bool = False,
    override: Sensitivity | None = None,
    at: datetime = T0,
) -> Person:
    """A person created in PRIVATE mode (any sensitivity is allowed there)."""
    return services.create_person(
        mode=PRIVATE,
        now=at,
        names=[NewName(name, NameLanguage.VI)],
        role=role,
        details=details or services.PersonDetails(),
        nsfw=nsfw,
        sensitivity_override=override,
    )


def link(
    a: Person,
    b: Person,
    *,
    kind: RelationshipKind = RelationshipKind.FRIEND,
    in_contact: bool = True,
    description: str = "",
) -> Relationship:
    return services.add_relationship(
        a.pk,
        mode=PRIVATE,
        now=T0,
        other_id=b.pk,
        kind=kind,
        in_contact=in_contact,
        description=description,
    )
