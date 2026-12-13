"""Shared labels for the finance admin and Markdown export."""

from apps.finance.models import Category, LedgerEntry
from shared.money import display_rate


def category_path(category: Category) -> str:
    return f"{category.parent.name} \u203a {category.name}" if category.parent else category.name


def ledger_rate(entry: LedgerEntry) -> str:
    if entry.to_wallet is None or entry.to_amount is None:
        return ""
    source, destination = entry.wallet.currency, entry.to_wallet.currency
    return display_rate(
        amount=entry.amount, minor_units=source.minor_units, code=source.code,
        to_amount=entry.to_amount, to_minor_units=destination.minor_units, to_code=destination.code,
    )  # fmt: skip
