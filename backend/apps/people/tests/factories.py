"""Test helpers for `people`. Synthetic data only; they call the services."""

from __future__ import annotations

from datetime import UTC, datetime

from apps.people import services
from apps.people.models import (
    Account,
    Person,
    PersonRole,
    Platform,
    Relationship,
    RelationshipKind,
)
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
        other_id=b.pk,
        kind=kind,
        in_contact=in_contact,
        description=description,
    )


def tiktok() -> Platform:
    return Platform.objects.get(name="TikTok")


def make_account(
    name: str = "Tài khoản thử",
    *,
    platform: Platform | None = None,
    handle: str = "thu_nghiem",
    external_id: str | None = None,
    url: str = "",
    person: Person | None = None,
    note: str = "",
    nsfw: bool = False,
    override: Sensitivity | None = None,
    at: datetime = T0,
) -> Account:
    """An account created in PRIVATE mode (any sensitivity is allowed there)."""
    return services.create_account(
        mode=PRIVATE,
        now=at,
        names=[NewName(name, NameLanguage.VI)],
        platform_id=(platform or tiktok()).pk,
        identity=services.AccountIdentity(handle=handle, external_id=external_id, url=url),
        person_id=person.pk if person else None,
        note=note,
        nsfw=nsfw,
        sensitivity_override=override,
    )
