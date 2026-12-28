"""Finance admin forms; the service layer owns every write.

A package, split by topic; importing it registers every admin class.
"""

from apps.finance.admin import categories, duplicates, ledger, report, wallet_checks, wallets
from apps.finance.admin.categories import CategoryAdmin
from apps.finance.admin.ledger import LedgerCurrencyFilter, LedgerEntryAdmin
from apps.finance.admin.wallets import WALLET_DATE_REQUIRED, WalletAdmin

__all__ = [
    "WALLET_DATE_REQUIRED",
    "CategoryAdmin",
    "LedgerCurrencyFilter",
    "LedgerEntryAdmin",
    "WalletAdmin",
    "categories",
    "duplicates",
    "ledger",
    "report",
    "wallet_checks",
    "wallets",
]
