"""Shared labels for the finance admin and Markdown export."""

from apps.finance.models import Category, LedgerEntry
from shared.money import display_amount, display_rate


def category_path(category: Category) -> str:
    return f"{category.parent.name} \u203a {category.name}" if category.parent else category.name


def wallet_text(entry: LedgerEntry) -> str:
    source = entry.wallet_name or ""
    return f"{source} → {entry.to_wallet_name or ''}" if entry.to_wallet_id is not None else source


def category_text(entry: LedgerEntry) -> str:
    return category_path(entry.category) if entry.category is not None else ""


def amount_text(entry: LedgerEntry) -> str:
    currency = entry.wallet.currency
    source = f"{display_amount(entry.amount, minor_units=currency.minor_units)} {currency.code}"
    if (
        entry.to_amount is None
        or entry.to_wallet is None
        or currency.pk == entry.to_wallet.currency_id
    ):
        return source
    destination = entry.to_wallet.currency
    amount = display_amount(entry.to_amount, minor_units=destination.minor_units)
    return f"{source} → {amount} {destination.code}"


def ledger_rate(entry: LedgerEntry) -> str:
    if entry.to_wallet is None or entry.to_amount is None:
        return ""
    source, destination = entry.wallet.currency, entry.to_wallet.currency
    return display_rate(
        amount=entry.amount, minor_units=source.minor_units, code=source.code,
        to_amount=entry.to_amount, to_minor_units=destination.minor_units, to_code=destination.code,
    )  # fmt: skip
