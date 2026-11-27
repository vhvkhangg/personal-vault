"""Writes for `people`: every write goes through here (CLAUDE.md hard rule 4).

A package, split by topic; other apps import from here only (`from apps.people import
services`), never from a submodule.
"""

from apps.people.services.accounts import (
    ACCOUNT_FIELDS,
    AccountExists,
    AccountIdentity,
    DuplicatePlatformName,
    HiddenAccountExists,
    InvalidAccountValue,
    InvalidPlatformName,
    PlatformsNeedPrivateMode,
    create_account,
    create_platform,
    rename_platform,
    update_account,
)
from apps.people.services.people import (
    LEAP_YEAR,
    PERSON_FIELDS,
    RANGES,
    RELATIONSHIP_FIELDS,
    DuplicateRelationship,
    InvalidPersonValue,
    InvalidRelationship,
    OnlyOneMe,
    PersonDetails,
    add_relationship,
    check_birthday,
    create_person,
    remove_relationship,
    update_person,
    update_relationship,
)

__all__ = [
    "ACCOUNT_FIELDS",
    "LEAP_YEAR",
    "PERSON_FIELDS",
    "RANGES",
    "RELATIONSHIP_FIELDS",
    "AccountExists",
    "AccountIdentity",
    "DuplicatePlatformName",
    "DuplicateRelationship",
    "HiddenAccountExists",
    "InvalidAccountValue",
    "InvalidPersonValue",
    "InvalidPlatformName",
    "InvalidRelationship",
    "OnlyOneMe",
    "PersonDetails",
    "PlatformsNeedPrivateMode",
    "add_relationship",
    "check_birthday",
    "create_account",
    "create_person",
    "create_platform",
    "remove_relationship",
    "rename_platform",
    "update_account",
    "update_person",
    "update_relationship",
]
