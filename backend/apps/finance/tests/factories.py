from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from apps.finance import services
from apps.finance.models import (
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    Recurring,
    RepeatUnit,
    Wallet,
    WalletType,
)
from apps.vault.models import Currency, NameLanguage
from apps.vault.services import NewName
from shared.privacy import PrivacyMode

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
NOW = datetime(2026, 12, 12, 18, tzinfo=UTC)  # already the 13th in Vietnam
MARK = "mẫu"  # in every synthetic text; Finance is never hidden


def uuid7_at(moment: datetime, seq: int = 1) -> UUID:
    """Build a deterministic UUIDv7 whose embedded UTC timestamp is `moment`."""
    ms = int(moment.timestamp() * 1000)
    return UUID(int=(ms << 80) | (7 << 76) | (0b10 << 62) | seq)


def currency_id(code: str) -> UUID:
    return Currency.objects.get(code=code).pk


def wallet_args(name: str = "Ví thử", **overrides: Any) -> dict[str, Any]:
    return {
        'now': NOW, 'names': [NewName(f'{name} {MARK}', NameLanguage.VI)],
        'wallet_type': WalletType.CASH, 'currency_id': currency_id('VND'),
        'opening_balance': '1500000', 'note': f'Ghi chú {MARK}', **overrides,
    }  # fmt: skip


def make_wallet(name: str = "Ví thử", **overrides: Any) -> Wallet:
    return services.create_wallet(mode=PRIVATE, **wallet_args(name, **overrides))


def make_category(
    name: str = 'Danh mục thử', *, flow: CategoryFlow = CategoryFlow.EXPENSE,
    parent_id: UUID | None = None,
) -> Category:  # fmt: skip
    return services.create_category(name=f"{name} {MARK}", flow=flow, parent_id=parent_id)


def book(wallet: Wallet, category: Category, amount: str, *, occurred_on: date) -> LedgerEntry:
    return services.create_ledger_entry(
        mode=PRIVATE, now=NOW, flow=LedgerFlow(category.flow), wallet_id=wallet.pk,
        category_id=category.pk, amount=amount, occurred_on=occurred_on, note=MARK,
    )  # fmt: skip


def transfer(
    wallet: Wallet, to_wallet: Wallet, amount: str, *, occurred_on: date,
    to_amount: str | None = None,
) -> LedgerEntry:  # fmt: skip
    return services.create_ledger_entry(
        mode=PRIVATE, now=NOW, flow=LedgerFlow.TRANSFER, wallet_id=wallet.pk,
        to_wallet_id=to_wallet.pk, amount=amount, to_amount=to_amount,
        occurred_on=occurred_on, note=MARK,
    )  # fmt: skip


def receive_ledger_entry(
    *,
    flow: LedgerFlow,
    wallet: Wallet,
    amount: int,
    occurred_on: date,
    category: Category | None = None,
    to_wallet: Wallet | None = None,
    to_amount: int | None = None,
    note: str = MARK,
) -> LedgerEntry:
    """Simulate a peer transaction arriving after one of its wallets was trashed locally."""
    return LedgerEntry.objects.create(
        flow=flow,
        wallet=wallet,
        amount=amount,
        category=category,
        to_wallet=to_wallet,
        to_amount=to_amount,
        occurred_on=occurred_on,
        note=note,
    )


def receive_recurring(
    *,
    wallet: Wallet,
    first_on: date,
    remind_from: date | None = None,
    name: str = MARK,
    flow: LedgerFlow = LedgerFlow.EXPENSE,
    amount: int | None = 100_000,
    category: Category | None = None,
    to_wallet: Wallet | None = None,
    unit: RepeatUnit = RepeatUnit.MONTH,
    every: int = 1,
    last_on: date | None = None,
) -> Recurring:
    """Simulate a peer repeat arriving after one of its wallets was trashed locally."""
    return Recurring.objects.create(
        name=name,
        flow=flow,
        wallet=wallet,
        amount=amount,
        category=category,
        to_wallet=to_wallet,
        unit=unit,
        every=every,
        first_on=first_on,
        last_on=last_on,
        remind_from=first_on if remind_from is None else remind_from,
    )
