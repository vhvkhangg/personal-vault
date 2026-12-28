"""Shared labels for the finance admin, conflict comparison and Markdown export."""

from apps.finance.models import Category, LedgerEntry, Recurring
from shared.money import display_amount, display_rate


def category_path(category: Category) -> str:
    return f"{category.parent.name} \u203a {category.name}" if category.parent else category.name


def wallet_text(entry: LedgerEntry | Recurring) -> str:
    source = entry.wallet_name or ""
    return f"{source} → {entry.to_wallet_name or ''}" if entry.to_wallet_id is not None else source


def category_text(entry: LedgerEntry | Recurring) -> str:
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


def recurring_amount_text(repeat: Recurring) -> str:
    if repeat.amount is None:
        return "—"
    currency = repeat.wallet.currency
    return f"{display_amount(repeat.amount, minor_units=currency.minor_units)} {currency.code}"


def recurring_schedule_text(repeat: Recurring) -> str:
    label = repeat.get_unit_display()
    if repeat.every == 1:
        return label
    unit_word = label.removeprefix("Mỗi ")
    return f"Mỗi {repeat.every} {unit_word}"


def look_alike_text(entry: LedgerEntry) -> str:
    parts = (f"{entry.occurred_on:%d/%m/%Y}", amount_text(entry), entry.note)
    return " · ".join(part for part in parts if part)


def ledger_conflict_name(entry: LedgerEntry) -> str:
    parts = (f"{entry.occurred_on:%d/%m/%Y}", amount_text(entry), wallet_text(entry), entry.note)
    return " · ".join(part for part in parts if part)


def ledger_rate(entry: LedgerEntry) -> str:
    if entry.to_wallet is None or entry.to_amount is None:
        return ""
    source, destination = entry.wallet.currency, entry.to_wallet.currency
    return display_rate(
        amount=entry.amount, minor_units=source.minor_units, code=source.code,
        to_amount=entry.to_amount, to_minor_units=destination.minor_units, to_code=destination.code,
    )  # fmt: skip
