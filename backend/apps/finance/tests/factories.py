from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from apps.finance import services
from apps.finance.models import Category, CategoryFlow, Wallet, WalletType
from apps.vault.models import Currency, NameLanguage
from apps.vault.services import NewName
from shared.privacy import PrivacyMode

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
NOW = datetime(2026, 12, 12, 18, tzinfo=UTC)  # already the 13th in Vietnam
CANARY = "CANARY-PRIVATE"


def currency_id(code: str) -> UUID:
    return Currency.objects.get(code=code).pk


def wallet_args(name: str = "Ví thử", **overrides: Any) -> dict[str, Any]:
    return {
        'now': NOW, 'names': [NewName(f'{name} {CANARY}', NameLanguage.VI)],
        'wallet_type': WalletType.CASH, 'currency_id': currency_id('VND'),
        'opening_balance': '1500000', 'note': f'Ghi chú {CANARY}', **overrides,
    }  # fmt: skip


def make_wallet(name: str = "Ví thử", **overrides: Any) -> Wallet:
    return services.create_wallet(mode=PRIVATE, **wallet_args(name, **overrides))


def make_category(
    name: str = 'Danh mục thử', *, flow: CategoryFlow = CategoryFlow.EXPENSE,
    parent_id: UUID | None = None,
) -> Category:  # fmt: skip
    return services.create_category(
        mode=PRIVATE, name=f"{name} {CANARY}", flow=flow, parent_id=parent_id
    )
