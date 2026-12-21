"""Hold incoming category and wallet edits that break local finance invariants."""

from uuid import UUID

from django.db import IntegrityError

from apps.finance import selectors, services
from apps.finance.models import Category, Wallet
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode


def check_received_category(category: Category) -> None:
    mode = PrivacyMode.PRIVATE  # sync reads the whole tree, independent of display mode
    current = selectors.category_rows(mode=mode).filter(pk=category.pk).first()
    if current is not None and current.flow != category.flow:
        raise IntegrityError("The category flow cannot change.")
    try:
        services.check_category_parent(
            mode=mode, flow=category.flow, parent_id=category.parent_id,
            category_id=category.pk,
        )  # fmt: skip
    except VaultError as error:
        raise IntegrityError(error.public_message) from None


def check_received_wallet(wallet: Wallet) -> None:
    mode = PrivacyMode.PRIVATE
    current_currency = selectors.wallet_currency(wallet.pk, mode=mode)
    if current_currency is not None and current_currency != wallet.currency_id:
        raise IntegrityError(services.WalletCurrencyFixed.public_message)
    if wallet.deleted_at is not None and selectors.wallet_has_entries(wallet.pk, mode=mode):
        raise IntegrityError(services.WalletHasEntries.public_message)


def check_received_wallet_delete(wallet_id: UUID) -> None:
    if selectors.wallet_has_entries(wallet_id, mode=PrivacyMode.PRIVATE):
        raise IntegrityError(services.WalletHasEntries.public_message)
