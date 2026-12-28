"""Hold incoming category and wallet edits that break local finance invariants, and refuse a
version the owner mixed in a conflict (`record_checks.register_edit`) that an edit by hand could
not make."""

from collections.abc import Collection
from uuid import UUID

from django.db import IntegrityError

from apps.finance import displays, selectors, services
from apps.finance.models import Category, LedgerEntry, Recurring, Wallet
from apps.vault.record_checks import Edit
from apps.vault.selectors import VaultError
from shared.money import format_amount
from shared.privacy import PrivacyMode


def check_received_category(category: Category) -> None:
    current = selectors.category_rows().filter(pk=category.pk).first()
    if current is not None and current.flow != category.flow:
        raise IntegrityError("The category flow cannot change.")
    try:
        services.check_category_parent(
            flow=category.flow, parent_id=category.parent_id, category_id=category.pk
        )
    except VaultError as error:
        raise IntegrityError(error.public_message) from None


def check_received_wallet(wallet: Wallet) -> None:
    current = selectors.stored_wallet(wallet.pk)
    if current is not None and current.currency_id != wallet.currency_id:
        raise IntegrityError(services.WalletCurrencyFixed.public_message)
    if wallet.deleted_at is not None and selectors.wallet_has_entries(wallet.pk):
        raise IntegrityError(services.WalletHasEntries.public_message)
    if wallet.deleted_at is not None and selectors.wallet_has_repeats(wallet.pk):
        raise IntegrityError(services.WalletHasRepeats.public_message)


def check_received_wallet_delete(wallet_id: UUID) -> None:
    if selectors.wallet_has_entries(wallet_id):
        raise IntegrityError(services.WalletHasEntries.public_message)
    if selectors.wallet_has_repeats(wallet_id):
        raise IntegrityError(services.WalletHasRepeats.public_message)


def check_edited_category(edit: Edit[Category]) -> None:
    category = edit.row
    services.check_category_parent(
        flow=category.flow, parent_id=category.parent_id, category_id=category.pk
    )


def check_edited_wallet(edit: Edit[Wallet]) -> None:
    wallet, current = edit.row, selectors.stored_wallet(edit.row.pk)
    if current is None or wallet.opened_on != current.opened_on:
        services.check_opened_on(wallet.opened_on, now=edit.now)
    if current is not None:
        services.check_wallet_entry_guards(
            current, currency_id=wallet.currency_id, opened_on=wallet.opened_on
        )


def check_edited_ledger_entry(edit: Edit[LedgerEntry]) -> None:
    """All its fields, and `entry_id`: an entry may not leave a closed wallet either."""
    entry = edit.row
    services.check_ledger_entry(
        mode=edit.mode, now=edit.now, entry_id=entry.pk,
        values={
            "flow": entry.flow, "wallet": entry.wallet_id, "category": entry.category_id,
            "to_wallet": entry.to_wallet_id, "occurred_on": entry.occurred_on, "note": entry.note,
            "amount": _typed(edit, entry.amount, entry.wallet_id),
            "to_amount": _typed(edit, entry.to_amount, entry.to_wallet_id),
            "not_duplicate": entry.not_duplicate,
        },
    )  # fmt: skip


def check_edited_recurring(edit: Edit[Recurring]) -> None:
    """Validate a mixed repeat in a conflict with the rules of an edit by hand."""
    repeat = edit.row
    services.check_recurring(
        mode=edit.mode,
        now=edit.now,
        recurring_id=repeat.pk,
        values={
            "name": repeat.name,
            "flow": repeat.flow,
            "wallet": repeat.wallet_id,
            "amount": _typed(edit, repeat.amount, repeat.wallet_id),
            "category": repeat.category_id,
            "to_wallet": repeat.to_wallet_id,
            "unit": repeat.unit,
            "every": repeat.every,
            "first_on": repeat.first_on,
            "last_on": repeat.last_on,
        },
    )


def ledger_entry_names(ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, str]:
    """Human-readable transaction summary for turn conflicts, read through visible selectors."""
    rows = selectors.with_ledger_wallet_names(
        selectors.ledger_rows(mode=mode).filter(pk__in=ids), mode=mode
    )
    return {entry.pk: displays.ledger_conflict_name(entry) for entry in rows}


def _typed(
    edit: Edit[LedgerEntry] | Edit[Recurring], amount: int | None, wallet_id: UUID | None
) -> str | None:
    """An amount as the owner would type it for that wallet."""
    if amount is None or wallet_id is None:
        return None
    wallet = selectors.get_wallet(wallet_id, mode=edit.mode)
    return format_amount(amount, minor_units=wallet.currency.minor_units)
