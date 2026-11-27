"""Writes for people and relationships (docs/modules/people.md → Use cases).

People are written through `vault.create_entry` / `save_with_stamp` and named through
`vault.add_name`, like every entry. A relationship write gives both people a new rev, so
sync sees it on either side (not a new `updated_at`, see `_stamp`). In PUBLIC mode no
write leaves a person PRIVATE.
"""

from __future__ import annotations

import calendar
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.people import selectors
from apps.people.models import (
    BIRTH_YEAR_MAX,
    BIRTH_YEAR_MIN,
    HEIGHT_CM_MAX,
    HEIGHT_CM_MIN,
    PUBLIC_ROLES,
    RELATIONSHIP_DESCRIPTION_MAX_LENGTH,
    WEIGHT_KG_MAX,
    WEIGHT_KG_MIN,
    Gender,
    Person,
    PersonRole,
    Relationship,
    RelationshipKind,
)
from apps.vault import services as vault
from apps.vault.selectors import ReferenceList, VaultError, get_reference
from shared.privacy import PrivacyMode, Sensitivity

LEAP_YEAR = 2000  # a birthday without a year may be 29/2

# Number fields and their ranges (month and day are checked together below).
RANGES = {
    "birth_year": (BIRTH_YEAR_MIN, BIRTH_YEAR_MAX),
    "birth_month": (1, 12),
    "birth_day": (1, 31),
    "height_cm": (HEIGHT_CM_MIN, HEIGHT_CM_MAX),
    "weight_kg": (WEIGHT_KG_MIN, WEIGHT_KG_MAX),
}
PERSON_FIELDS = frozenset({"role", "country", "gender", "note", *RANGES})
RELATIONSHIP_FIELDS = frozenset({"kind", "in_contact", "description"})


class InvalidPersonValue(VaultError, ValueError):
    """A person needs a name and a known role; numbers in range; a real birthday."""

    public_message = (
        "A person needs a name and a known role; year 1000-2100, height 50-250 cm, weight"
        " 20-300 kg; a birthday needs a month and a day that exist."
    )


class OnlyOneMe(VaultError):
    """There is already a "Chính tôi" (perhaps in the trash)."""

    public_message = 'There is already a "Chính tôi" (look in the trash too).'


class InvalidRelationship(VaultError, ValueError):
    """Two different people, a known kind, a description up to 200 characters."""

    public_message = (
        "A relationship links two different people, with a known kind and a description"
        " up to 200 characters."
    )


class DuplicateRelationship(VaultError):
    """These two people already have a relationship of this kind."""

    public_message = "These two people already have a relationship of this kind."


@dataclass(frozen=True)
class PersonDetails:
    """A new person's facts besides names and role; the country as an id."""

    country_id: UUID | None = None
    gender: str = ""
    birth_year: int | None = None
    birth_month: int | None = None
    birth_day: int | None = None
    height_cm: int | None = None
    weight_kg: int | None = None
    note: str = ""

    def as_changes(self) -> dict[str, object]:
        values = {f.name: getattr(self, f.name) for f in fields(self)}
        values["country"] = values.pop("country_id")
        return values


def _text(value: object, *, max_length: int | None, error: type[VaultError]) -> str:
    if not isinstance(value, str):
        raise error
    cleaned = unicodedata.normalize("NFC", value).strip()
    if max_length is not None and len(cleaned) > max_length:
        raise error
    return cleaned


def _person_values(
    changes: Mapping[str, object], *, mode: PrivacyMode, current: Person | None
) -> dict[str, Any]:
    """The checked model values for `changes`; the birthday is checked on the result."""
    values: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "role":
            if value not in PersonRole.values:
                raise InvalidPersonValue
            values[key] = value
        elif key == "country":
            if value is not None and not isinstance(value, UUID):
                raise InvalidPersonValue
            values[key] = (
                None if value is None else get_reference(ReferenceList.COUNTRY, value, mode=mode)
            )
        elif key == "gender":
            if value not in ("", *Gender.values):
                raise InvalidPersonValue
            values[key] = value
        elif key == "note":
            values[key] = _text(value, max_length=None, error=InvalidPersonValue)
        elif key in RANGES:
            low, high = RANGES[key]
            if value is not None and (type(value) is not int or not low <= value <= high):
                raise InvalidPersonValue
            values[key] = value
        else:
            raise InvalidPersonValue
    result = {key: values.get(key, getattr(current, key, None)) for key in RANGES}
    check_birthday(year=result["birth_year"], month=result["birth_month"], day=result["birth_day"])
    return values


def check_birthday(*, year: int | None, month: int | None, day: int | None) -> None:
    """A birthday is a month and a day that exist (29/2 only in a leap year, or with no
    year); the admin form shows the same rule as a form error."""
    if month is None and day is None:
        return
    if month is None or day is None or not 1 <= month <= 12:
        raise InvalidPersonValue
    if day > calendar.monthrange(year or LEAP_YEAR, month)[1]:
        raise InvalidPersonValue


def _refuse_private_role(role: object, *, mode: PrivacyMode) -> None:
    # Before anything else, so PUBLIC mode never learns whether a "Chính tôi" exists.
    if mode is not PrivacyMode.PRIVATE and role not in PUBLIC_ROLES:
        raise vault.PrivateRecordNeedsPrivateMode


@transaction.atomic
def create_person(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    role: PersonRole,
    details: PersonDetails = PersonDetails(),  # noqa: B008 - frozen, never mutated
    nsfw: bool = False,
    sensitivity_override: Sensitivity | None = None,
) -> Person:
    if role not in PersonRole.values or not names:
        raise InvalidPersonValue
    _refuse_private_role(role, mode=mode)
    vault.refuse_public_pin(mode=mode, current=None, new=sensitivity_override)
    values = _person_values(details.as_changes(), mode=mode, current=None)
    try:
        with transaction.atomic():  # savepoint: the one-"Chính tôi" constraint
            person = vault.create_entry(
                Person,
                now=now,
                role=role,
                nsfw=nsfw,
                sensitivity_override=sensitivity_override,
                **values,
            )
    except IntegrityError:
        if role != PersonRole.ME:
            raise
        raise OnlyOneMe from None
    vault.ensure_still_visible(person.pk, mode=mode)
    for position, name in enumerate(names):
        vault.add_name(
            person.pk, mode=mode, text=name.text, language=name.language,
            primary=position == 0, now=now,
        )  # fmt: skip
    return selectors.get_person(person.pk, mode=mode)


@transaction.atomic
def update_person(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Person:
    """Change only the keys given; an empty change writes nothing. Sensitivity has its
    own vault service, `set_sensitivity`."""
    person = selectors.get_person(entry_id, mode=mode)
    if set(changes) - PERSON_FIELDS:
        raise InvalidPersonValue
    if "role" in changes:
        if changes["role"] not in PersonRole.values:
            raise InvalidPersonValue
        if changes["role"] == PersonRole.ME:  # before the constraint can say one exists
            _refuse_private_role(changes["role"], mode=mode)
    values = _person_values(changes, mode=mode, current=person)
    changed = [key for key, value in values.items() if getattr(person, key) != value]
    if not changed:
        return person
    for key in changed:
        setattr(person, key, values[key])
    try:
        with transaction.atomic():  # savepoint: the one-"Chính tôi" constraint
            vault.save_with_stamp(person, now=now, fields=changed)
    except IntegrityError:
        if person.role != PersonRole.ME:
            raise
        raise OnlyOneMe from None
    vault.ensure_still_visible(person.pk, mode=mode)
    return selectors.get_person(person.pk, mode=mode)


# --- relationships --------------------------------------------------------------------


def _relationship_values(changes: Mapping[str, object]) -> dict[str, Any]:
    if set(changes) - RELATIONSHIP_FIELDS:
        raise InvalidRelationship
    values: dict[str, Any] = {}
    if "kind" in changes:
        if changes["kind"] not in RelationshipKind.values:
            raise InvalidRelationship
        values["kind"] = changes["kind"]
    if "in_contact" in changes:
        if type(changes["in_contact"]) is not bool:
            raise InvalidRelationship
        values["in_contact"] = changes["in_contact"]
    if "description" in changes:
        values["description"] = _text(
            changes["description"],
            max_length=RELATIONSHIP_DESCRIPTION_MAX_LENGTH,
            error=InvalidRelationship,
        )
    return values


def _stamp(*people: Person, mode: PrivacyMode) -> None:
    # A new rev for sync on both sides, but no new `updated_at`: the other end may be
    # hidden, and a moved date would show that something happened (vault.bump_rev).
    for person in people:
        vault.bump_rev(person)
        vault.ensure_still_visible(person.pk, mode=mode)


def _save(relationship: Relationship, *, fields: Sequence[str] | None = None) -> None:
    try:
        with transaction.atomic():  # savepoint: one relationship per pair and kind
            if fields is None:
                relationship.save(force_insert=True)
            else:
                relationship.save(update_fields=fields)
    except IntegrityError:
        raise DuplicateRelationship from None


@transaction.atomic
def add_relationship(
    person_id: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    other_id: UUID,
    kind: str,
    in_contact: bool = True,
    description: str = "",
) -> Relationship:
    """Link two people of any role; both resolve by mode (a hidden one is not found)."""
    person = selectors.get_person(person_id, mode=mode)
    other = selectors.get_person(other_id, mode=mode)
    if person.pk == other.pk:
        raise InvalidRelationship
    values = _relationship_values(
        {"kind": kind, "in_contact": in_contact, "description": description}
    )
    first, second = sorted((person, other), key=lambda p: p.pk)
    relationship = Relationship(person_a=first, person_b=second, **values)
    _save(relationship)
    _stamp(first, second, mode=mode)
    return relationship


@transaction.atomic
def update_relationship(
    relationship_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Relationship:
    relationship = selectors.get_relationship(relationship_id, mode=mode)
    values = _relationship_values(changes)
    changed = [key for key, value in values.items() if getattr(relationship, key) != value]
    if not changed:  # nothing to change: no write, no sync churn
        return relationship
    for key in changed:
        setattr(relationship, key, values[key])
    _save(relationship, fields=changed)
    _stamp(relationship.person_a, relationship.person_b, mode=mode)
    return relationship


@transaction.atomic
def remove_relationship(relationship_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    relationship = selectors.get_relationship(relationship_id, mode=mode)
    people = (relationship.person_a, relationship.person_b)
    relationship.delete()
    _stamp(*people, mode=mode)
