from datetime import date
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field, StrictBool

from apps.people.models import (
    CHARACTER_MAX_LENGTH,
    Account,
    CreditRole,
    FollowStatus,
    Gender,
    Person,
    PersonRole,
    RelationshipKind,
)
from apps.people.selectors import (
    ACCOUNT_DECIDED_ON,
    ACCOUNT_PERSON,
    ACCOUNT_PERSON_NAME,
    ACCOUNT_STATUS,
    AccountMatch,
    Prefill,
    relationship_kinds,
)
from apps.vault.schemas import EntryOut, NameIn


class PersonIn(Schema):
    """No `nsfw` key: the path says the mark (`/api/nsfw/…` creates NSFW ones)."""

    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    role: PersonRole
    relationships: list[RelationshipKind] = Field(default_factory=list)
    relationship_note: str = ""  # length: the service's rule (after NFC and trimming)
    lost_contact: StrictBool = False
    country: UUID | None = None
    gender: Gender | None = None
    birth_year: int | None = None
    birth_month: int | None = None
    birth_day: int | None = None
    height_cm: int | None = None
    weight_kg: int | None = None
    note: str = ""


class PersonPatch(Schema):
    """Only the keys sent are changed; the NSFW mark has its own vault service."""

    role: PersonRole | None = None
    relationships: list[RelationshipKind] | None = None
    relationship_note: str | None = None
    lost_contact: StrictBool | None = None
    country: UUID | None = None
    gender: Gender | None = None
    birth_year: int | None = None
    birth_month: int | None = None
    birth_day: int | None = None
    height_cm: int | None = None
    weight_kg: int | None = None
    note: str | None = None


class PersonOut(EntryOut):
    role: str
    relationships: list[str]
    relationship_note: str
    lost_contact: bool
    country: UUID | None
    gender: str
    birth_year: int | None
    birth_month: int | None
    birth_day: int | None
    height_cm: int | None
    weight_kg: int | None
    note: str

    @staticmethod
    def resolve_relationships(person: Person) -> list[str]:
        return [str(kind) for kind in relationship_kinds(person)]

    @staticmethod
    def resolve_country(person: Person) -> UUID | None:
        return person.country_id


class PersonRefOut(Schema):
    id: UUID
    name: str
    role: str


class DecisionIn(Schema):
    status: FollowStatus
    decided_on: date | None = None  # today (Vietnam time) when left out
    reason: str = ""  # lengths: the service's rule (after NFC and trimming)
    seen_at: str = ""


class DecisionPatch(Schema):
    status: FollowStatus | None = None
    decided_on: date | None = None
    reason: str | None = None
    seen_at: str | None = None


class DecisionOut(Schema):
    id: UUID
    status: str
    decided_on: date
    reason: str
    seen_at: str


class CurrentDecisionOut(Schema):
    status: str
    decided_on: date


class AccountIn(Schema):
    """No `nsfw` key: the path says the mark (`/api/nsfw/…` creates NSFW ones)."""

    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    platform: UUID
    handle: str = ""
    external_id: str | None = None
    url: str = ""
    person: UUID | None = None
    note: str = ""
    decision: DecisionIn | None = None  # the first follow decision, in the same step


class AccountPatch(Schema):
    """Only the keys sent are changed; the NSFW mark has its own vault service."""

    platform: UUID | None = None
    handle: str | None = None
    external_id: str | None = None
    url: str | None = None
    person: UUID | None = None
    note: str | None = None


class PlatformOut(Schema):
    id: UUID
    name: str
    seeded: bool


class PlatformRefOut(Schema):
    id: UUID
    name: str


class NamedRefOut(Schema):
    id: UUID
    name: str


class AccountOut(EntryOut):
    platform: PlatformRefOut
    handle: str
    external_id: str | None
    url: str
    person: NamedRefOut | None
    note: str
    decision: CurrentDecisionOut | None

    @staticmethod
    def resolve_decision(account: Account) -> dict[str, object] | None:
        status = getattr(account, ACCOUNT_STATUS, None)  # the selector's annotation
        if status is None:
            return None
        return {"status": status, "decided_on": getattr(account, ACCOUNT_DECIDED_ON, None)}

    @staticmethod
    def resolve_person(account: Account) -> dict[str, object] | None:
        # Read from the selector's annotations (the both-ends rule), never `holder_id`.
        person_id = getattr(account, ACCOUNT_PERSON, None)
        if person_id is None:
            return None
        return {"id": person_id, "name": getattr(account, ACCOUNT_PERSON_NAME, None) or ""}


class PlatformIn(Schema):
    name: str = Field(max_length=200)


class CheckIn(Schema):
    """POST only: what was pasted never goes into a URL or a log."""

    text: str = Field(max_length=500)
    platform: UUID | None = None


class AccountMatchOut(Schema):
    id: UUID
    name: str
    platform: str
    handle: str
    matched_by: str  # MatchedBy
    in_trash: bool
    status: str | None
    decided_on: date | None

    @staticmethod
    def resolve_id(match: AccountMatch) -> UUID:
        return match.account_id


class PrefillOut(Schema):
    platform: UUID | None
    handle: str | None
    external_id: str | None
    url: str | None
    name: str | None

    @staticmethod
    def resolve_platform(prefill: Prefill) -> UUID | None:
        return prefill.platform_id


class CheckOut(Schema):
    matches: list[AccountMatchOut]
    nsfw_exact: bool
    nsfw_similar: bool
    message: str | None
    prefill: PrefillOut | None


class CreditIn(Schema):
    person: UUID
    role: CreditRole
    character: str = Field("", max_length=CHARACTER_MAX_LENGTH * 2)  # the rule: the service's
    # A rank among the credits this mode sees (1 is the first), as answers show it;
    # after the last one when left out, and with the PIN also when past the end.
    position: int | None = None


class CreditPatch(Schema):
    """Only the keys sent are changed."""

    role: CreditRole | None = None
    character: str | None = Field(None, max_length=CHARACTER_MAX_LENGTH * 2)
    position: int | None = None  # a rank, as answers show it


class WorkRefOut(Schema):
    id: UUID
    kind: str  # "fiction.fiction" or "film.film"
    name: str


class CreditOut(Schema):
    id: UUID
    role: str
    character: str
    position: int
    work: WorkRefOut
    person: PersonRefOut
