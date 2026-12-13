from datetime import date, datetime
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field

from apps.finance.models import Category, CategoryFlow, Wallet, WalletType
from apps.vault.schemas import EntryOut, EntryTagOut, NameIn, NameOut
from shared.money import format_amount


class WalletIn(Schema):
    names: list[NameIn] = Field(max_length=20)
    wallet_type: WalletType
    currency: UUID
    opening_balance: str
    opened_on: date | None = None
    note: str = ""


class WalletPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    wallet_type: WalletType | None = None
    currency: UUID | None = None
    opening_balance: str | None = None
    opened_on: date | None = None  # The service rejects an explicit null with the date error.
    closed: bool | None = None
    note: str | None = None


class WalletCurrencyOut(Schema):
    id: UUID
    code: str
    minor_units: int


class WalletOut(EntryOut):
    wallet_type: WalletType
    currency: WalletCurrencyOut
    opening_balance: str
    opened_on: date
    closed: bool
    note: str

    @staticmethod
    def resolve_opening_balance(wallet: Wallet) -> str:
        return format_amount(wallet.opening_balance, minor_units=wallet.currency.minor_units)


class WalletDetailOut(WalletOut):
    names: list[NameOut] = Field(validation_alias="pv_wallet_names")
    tags: list[EntryTagOut] = Field(validation_alias="pv_wallet_tags")
    created_at: datetime
    updated_at: datetime


class CategoryIn(Schema):
    name: str
    flow: CategoryFlow
    parent: UUID | None = None


class CategoryPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    parent: UUID | None = None


class CategoryOut(Schema):
    id: UUID
    name: str
    flow: CategoryFlow
    parent: UUID | None
    seeded: bool

    @staticmethod
    def resolve_parent(category: Category) -> UUID | None:
        return category.parent_id
