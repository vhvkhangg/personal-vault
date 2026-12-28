"""Writes for people and their relationships with the owner (docs/modules/people.md → Use cases).

People are created and named through `vault.create_named_entry` and updated through
`vault.save_with_stamp`. A person's relationships are child rows written in the person's
transaction, stamping the person once per change.
"""

from __future__ import annotations

import calendar
import unicodedata
from collections.abc import Collection, Mapping, Sequence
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
    ONLY_ONE_ME_MESSAGE,
    RELATIONSHIP_NOTE_MAX_LENGTH,
    WEIGHT_KG_MAX,
    WEIGHT_KG_MIN,
    Gender,
    Person,
    PersonRelationship,
    PersonRole,
    RelationshipKind,
)
from apps.vault import services as vault
from apps.vault.selectors import NSFW_EXACT_MESSAGE, ReferenceList, VaultError, get_reference
from shared.privacy import PrivacyMode

LEAP_YEAR = 2000  # a birthday without a year may be 29/2

# Number fields and their ranges (month and day are checked together below).
RANGES = {
    "birth_year": (BIRTH_YEAR_MIN, BIRTH_YEAR_MAX),
    "birth_month": (1, 12),
    "birth_day": (1, 31),
    "height_cm": (HEIGHT_CM_MIN, HEIGHT_CM_MAX),
    "weight_kg": (WEIGHT_KG_MIN, WEIGHT_KG_MAX),
}
PERSON_FIELDS = frozenset(
    {
        "role",
        "relationships",
        "relationship_note",
        "lost_contact",
        "country",
        "gender",
        "note",
        *RANGES,
    }
)


class InvalidPersonValue(VaultError, ValueError):
    """A person needs a name and a known role; numbers in range; a real birthday; valid
    relationships and a relationship note up to 200 characters."""

    public_message = (
        "Người cần có tên và loại người; năm sinh từ 1000 đến 2100, chiều cao từ 50 đến 250 cm, "
        "cân nặng từ 20 đến 300 kg; sinh nhật cần ngày và tháng có thật; quan hệ phải có trong "
        "danh sách và mô tả quan hệ tối đa 200 ký tự."
    )


class OnlyOneMe(VaultError):
    """There is already a "Chính tôi" (perhaps in the trash)."""

    public_message = ONLY_ONE_ME_MESSAGE


class HiddenMeExists(OnlyOneMe):
    """The "Chính tôi" there is hidden: only the fixed dedup text (privacy.md)."""

    public_message = NSFW_EXACT_MESSAGE


class MeHasNoRelationship(VaultError):
    """The owner ("Chính tôi") has no relationship with themselves."""

    public_message = (
        "“Chính tôi” không có quan hệ với chính mình: bỏ chọn các quan hệ, xóa mô tả và bỏ "
        "tick “Không còn liên lạc”."
    )


@dataclass(frozen=True)
class PersonDetails:
    """A new person's facts besides names and role; the country as an id."""

    relationships: Sequence[str] = ()
    relationship_note: str = ""
    lost_contact: bool = False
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


def _stored_relationships(value: object) -> frozenset[str]:
    """Turn a chosen list/tuple into the non-stranger kinds to store; drops "stranger"
    and doubles."""
    if not isinstance(value, (list, tuple)):
        raise InvalidPersonValue
    kinds: set[str] = set()
    for item in value:
        if not isinstance(item, str) or item not in RelationshipKind.values:
            raise InvalidPersonValue
        if item != RelationshipKind.STRANGER:
            kinds.add(item)
    return frozenset(kinds)


def _person_values(
    changes: Mapping[str, object], *, mode: PrivacyMode, current: Person | None
) -> tuple[dict[str, Any], frozenset[str] | None]:
    """The checked model values and optional stored relationship kinds for `changes`; the
    birthday is checked on the result."""
    values: dict[str, Any] = {}
    relationships: frozenset[str] | None = None
    for key, value in changes.items():
        if key == "role":
            if value not in PersonRole.values:
                raise InvalidPersonValue
            values[key] = value
        elif key == "relationships":
            relationships = _stored_relationships(value)
        elif key == "relationship_note":
            values[key] = _text(
                value, max_length=RELATIONSHIP_NOTE_MAX_LENGTH, error=InvalidPersonValue
            )
        elif key == "lost_contact":
            if type(value) is not bool:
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
    return values, relationships


def check_birthday(*, year: int | None, month: int | None, day: int | None) -> None:
    """A birthday is a month and a day that exist (29/2 only in a leap year, or with no
    year); the admin form shows the same rule as a form error."""
    if month is None and day is None:
        return
    if month is None or day is None or not 1 <= month <= 12:
        raise InvalidPersonValue
    if day > calendar.monthrange(year or LEAP_YEAR, month)[1]:
        raise InvalidPersonValue


def check_me_relationships(
    *,
    role: str,
    relationships: Collection[str],
    relationship_note: str,
    lost_contact: bool,
) -> None:
    """ "Chính tôi" has no relationship with themselves: the service, admin form and
    sync edit check all ask here."""
    if role != PersonRole.ME:
        return
    has_kind = any(kind != RelationshipKind.STRANGER for kind in relationships)
    if has_kind or relationship_note.strip() or lost_contact:
        raise MeHasNoRelationship


def refuse_second_me(role: str, *, mode: PrivacyMode, exclude: UUID | None) -> None:
    """One "Chính tôi". A clash with a hidden one says only the fixed dedup text
    (privacy.md → Dedup). The admin form asks this too, before the database rule."""
    if role != PersonRole.ME:
        return
    others = Person.objects.filter(role=PersonRole.ME)
    if exclude is not None:
        others = others.exclude(pk=exclude)
    if not others.exists():
        return
    if selectors.any_seen(others, mode=mode):
        raise OnlyOneMe
    raise HiddenMeExists


def _insert_relationships(person_id: UUID, kinds: Collection[str]) -> None:
    if not kinds:
        return
    PersonRelationship.objects.bulk_create(
        PersonRelationship(person_id=person_id, kind=kind)
        for kind in RelationshipKind.values
        if kind in kinds
    )


@transaction.atomic
def create_person(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    role: PersonRole,
    details: PersonDetails = PersonDetails(),  # frozen, never mutated
    nsfw: bool = False,
) -> Person:
    vault.check_nsfw(Person.entry_kind(), mode=mode, nsfw=nsfw)  # before any lookup
    if role not in PersonRole.values or not names:
        raise InvalidPersonValue
    values, relationships = _person_values(details.as_changes(), mode=mode, current=None)
    wanted = relationships or frozenset()
    check_me_relationships(
        role=role,
        relationships=wanted,
        relationship_note=values["relationship_note"],
        lost_contact=values["lost_contact"],
    )
    try:
        with transaction.atomic():  # savepoint: the one-"Chính tôi" constraint
            entry_id = vault.create_named_entry(
                Person,
                mode=mode,
                now=now,
                names=names,
                role=role,
                nsfw=nsfw,
                **values,
            )
            _insert_relationships(entry_id, wanted)
    except IntegrityError:
        refuse_second_me(role, mode=mode, exclude=None)
        raise
    return selectors.get_person(entry_id, mode=mode)


@transaction.atomic
def update_person(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Person:
    """Change only the keys given; an empty change writes nothing. The NSFW mark has its
    own vault service, `set_nsfw`."""
    person = selectors.get_person(entry_id, mode=mode)
    if set(changes) - PERSON_FIELDS:
        raise InvalidPersonValue
    values, wanted = _person_values(changes, mode=mode, current=person)
    current_kinds = frozenset(
        PersonRelationship.objects.filter(person=person).values_list("kind", flat=True)
    )
    result_kinds = current_kinds if wanted is None else wanted
    check_me_relationships(
        role=values.get("role", person.role),
        relationships=result_kinds,
        relationship_note=values.get("relationship_note", person.relationship_note),
        lost_contact=values.get("lost_contact", person.lost_contact),
    )
    changed = [key for key, value in values.items() if getattr(person, key) != value]
    to_add = result_kinds - current_kinds
    to_remove = current_kinds - result_kinds
    if not changed and not to_add and not to_remove:
        return person
    for key in changed:
        setattr(person, key, values[key])
    try:
        with transaction.atomic():  # savepoint: the one-"Chính tôi" constraint
            if to_remove:
                PersonRelationship.objects.filter(person=person, kind__in=to_remove).delete()
            _insert_relationships(person.pk, to_add)
            vault.save_with_stamp(person, now=now, fields=changed)
    except IntegrityError:
        refuse_second_me(person.role, mode=mode, exclude=person.pk)
        raise
    return selectors.get_person(person.pk, mode=mode)
