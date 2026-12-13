from datetime import date, datetime
from typing import cast
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field

from apps.finance.models import Category, CategoryFlow, LedgerEntry, LedgerFlow, Wallet, WalletType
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
    balance: str
    opened_on: date
    closed: bool
    note: str

    @staticmethod
    def resolve_opening_balance(wallet: Wallet) -> str:
        return format_amount(wallet.opening_balance, minor_units=wallet.currency.minor_units)

    @staticmethod
    def resolve_balance(wallet: Wallet) -> str:
        return format_amount(wallet.balance, minor_units=wallet.currency.minor_units)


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


class LedgerFilters(Schema):
    wallet: UUID | None = None
    flow: LedgerFlow | None = None
    category: UUID | None = None
    date_from: date | None = Field(None, alias="from")
    date_to: date | None = Field(None, alias="to")


class LedgerIn(Schema):
    flow: LedgerFlow
    wallet: UUID
    amount: str
    category: UUID | None = None
    to_wallet: UUID | None = None
    to_amount: str | None = None
    occurred_on: date | None = None
    note: str = ""


class LedgerPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    flow: LedgerFlow | None = None
    wallet: UUID | None = None
    amount: str | None = None
    category: UUID | None = None
    to_wallet: UUID | None = None
    to_amount: str | None = None
    occurred_on: date | None = None
    note: str | None = None


class LedgerOut(Schema):
    id: UUID
    flow: LedgerFlow
    wallet: UUID
    amount: str
    currency: str
    category: UUID | None
    to_wallet: UUID | None
    to_amount: str | None
    to_currency: str | None
    occurred_on: date
    note: str

    @staticmethod
    def resolve_wallet(entry: LedgerEntry) -> UUID:
        return cast(UUID, entry.wallet_id)

    @staticmethod
    def resolve_amount(entry: LedgerEntry) -> str:
        return format_amount(entry.amount, minor_units=entry.wallet.currency.minor_units)

    @staticmethod
    def resolve_currency(entry: LedgerEntry) -> str:
        return entry.wallet.currency.code

    @staticmethod
    def resolve_category(entry: LedgerEntry) -> UUID | None:
        return entry.category_id

    @staticmethod
    def resolve_to_wallet(entry: LedgerEntry) -> UUID | None:
        return entry.to_wallet_id

    @staticmethod
    def resolve_to_amount(entry: LedgerEntry) -> str | None:
        if entry.to_wallet is None or entry.to_amount is None:
            return None
        return format_amount(entry.to_amount, minor_units=entry.to_wallet.currency.minor_units)

    @staticmethod
    def resolve_to_currency(entry: LedgerEntry) -> str | None:
        return entry.to_wallet.currency.code if entry.to_wallet is not None else None
