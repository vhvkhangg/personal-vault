"""Finance writes, with mode checked before every lookup."""

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import cast
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.finance import selectors
from apps.finance.models import (
    CATEGORY_NAME_MAX_LENGTH,
    FIRST_OPENED_ON,
    LAST_OPENED_ON,
    Category,
    CategoryFlow,
    Wallet,
    WalletType,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Currency
from shared.money import AmountOutOfRange, InvalidAmount, format_amount, parse_amount
from shared.privacy import PrivacyMode

WALLET_FIELDS = ("wallet_type", "currency", "opening_balance", "opened_on", "closed", "note")
CATEGORY_FIELDS = ("name", "parent")


class FinanceNeedsPrivateMode(vault_reads.VaultError):
    public_message = "Finance is used in PRIVATE mode only."


class InvalidWalletValue(vault_reads.VaultError):
    public_message = "The wallet fields are invalid."


class InvalidWalletDate(vault_reads.VaultError):
    public_message = "The opening date must be between 1900-01-01 and 2100-12-31."


class InvalidWalletAmount(vault_reads.VaultError):
    public_message = "Enter a decimal amount with the precision of the currency."


class WalletAmountOutOfRange(vault_reads.VaultError):
    public_message = "The amount is outside the allowed range."


class InvalidCategoryValue(vault_reads.VaultError):
    public_message = "The category fields are invalid."


class InvalidCategoryName(vault_reads.VaultError):
    public_message = "A category name needs a letter or digit and at most 50 characters."


class DuplicateCategoryName(vault_reads.VaultError):
    public_message = "This category name is already used among its siblings."


class InvalidCategoryParent(vault_reads.VaultError):
    public_message = "Choose a top-level parent in the same flow for a category without children."


class CategoryInUse(vault_reads.VaultError):
    public_message = "A category with children cannot be deleted."


def _require_private(mode: PrivacyMode) -> None:
    if mode is not PrivacyMode.PRIVATE:
        raise FinanceNeedsPrivateMode


def _currency(currency_id: object, *, mode: PrivacyMode) -> Currency:
    if not isinstance(currency_id, UUID):
        raise InvalidWalletValue
    return cast(
        Currency,
        vault_reads.get_reference(vault_reads.ReferenceList.CURRENCY, currency_id, mode=mode),
    )


def _wallet_amount(value: object, *, currency: Currency) -> int:
    if not isinstance(value, str):
        raise InvalidWalletAmount
    try:
        return parse_amount(value, minor_units=currency.minor_units)
    except InvalidAmount:
        raise InvalidWalletAmount from None
    except AmountOutOfRange:
        raise WalletAmountOutOfRange from None


def _wallet_date(value: object) -> date:
    if (
        not isinstance(value, date)
        or isinstance(value, datetime)
        or not FIRST_OPENED_ON <= value <= LAST_OPENED_ON
    ):
        raise InvalidWalletDate
    return value


def _wallet_type(value: object) -> WalletType:
    if not isinstance(value, str) or value not in WalletType.values:
        raise InvalidWalletValue
    return WalletType(value)


def _wallet_note(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidWalletValue
    return unicodedata.normalize("NFC", value).strip()


@transaction.atomic
def create_wallet(
    *, mode: PrivacyMode, now: datetime, names: Sequence[vault.NewName], wallet_type: WalletType,
    currency_id: UUID, opening_balance: str, opened_on: date | None = None, note: str = '',
) -> Wallet:  # fmt: skip
    _require_private(mode)
    if not names:
        raise vault.InvalidName
    currency = _currency(currency_id, mode=mode)
    wallet = vault.create_entry(
        Wallet, now=now, wallet_type=_wallet_type(wallet_type), currency=currency,
        opening_balance=_wallet_amount(opening_balance, currency=currency),
        opened_on=_wallet_date(timezone.localdate(now) if opened_on is None else opened_on),
        note=_wallet_note(note),
    )  # fmt: skip
    vault.add_names(wallet.pk, names, mode=mode, now=now)
    return selectors.get_wallet(wallet.pk, mode=mode)


@transaction.atomic
def update_wallet(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Wallet:
    _require_private(mode)
    wallet = selectors.get_wallet(entry_id, mode=mode)
    if not changes:
        return wallet
    if changes.keys() - set(WALLET_FIELDS):
        raise InvalidWalletValue
    old_currency = wallet.currency
    if "currency" in changes:
        wallet.currency = _currency(changes["currency"], mode=mode)
    fields = list(changes)
    if "opening_balance" in changes:
        wallet.opening_balance = _wallet_amount(
            changes["opening_balance"], currency=wallet.currency
        )
    elif wallet.currency_id != old_currency.pk:
        old_text = format_amount(wallet.opening_balance, minor_units=old_currency.minor_units)
        wallet.opening_balance = _wallet_amount(old_text, currency=wallet.currency)
        fields.append("opening_balance")
    if "wallet_type" in changes:
        wallet.wallet_type = _wallet_type(changes["wallet_type"])
    if "opened_on" in changes:
        wallet.opened_on = _wallet_date(changes["opened_on"])
    if "closed" in changes:
        closed = changes["closed"]
        if not isinstance(closed, bool):
            raise InvalidWalletValue
        wallet.closed = closed
    if "note" in changes:
        wallet.note = _wallet_note(changes["note"])
    vault.save_with_stamp(wallet, now=now, fields=fields)
    return wallet


def check_category_parent(
    *, mode: PrivacyMode, flow: str, parent_id: object, category_id: UUID | None = None,
) -> Category | None:  # fmt: skip
    """Resolve and validate a parent against the current tree for local and sync writes."""
    _require_private(mode)
    if flow not in CategoryFlow.values or (
        parent_id is not None and not isinstance(parent_id, UUID)
    ):
        raise InvalidCategoryValue
    if parent_id is None:
        return None
    if parent_id == category_id:
        raise InvalidCategoryParent
    parent = selectors.get_category(parent_id, mode=mode)
    if (
        parent.parent_id is not None
        or parent.flow != flow
        or (
            category_id is not None
            and selectors.category_rows(mode=mode).filter(parent_id=category_id).exists()
        )
    ):
        raise InvalidCategoryParent
    return parent


def _category_fields(
    name: object, *, mode: PrivacyMode, flow: str, parent_id: object, exclude: UUID | None,
) -> tuple[str, str, Category | None]:  # fmt: skip
    if not isinstance(name, str):
        raise InvalidCategoryName
    cleaned = unicodedata.normalize("NFC", name).strip()
    normalized = vault.normalized_if_valid(cleaned, max_length=CATEGORY_NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidCategoryName
    parent = check_category_parent(mode=mode, flow=flow, parent_id=parent_id, category_id=exclude)
    siblings = selectors.category_rows(mode=mode).filter(
        flow=flow, parent=parent, normalized=normalized
    )
    if exclude is not None:
        siblings = siblings.exclude(pk=exclude)
    if siblings.exists():
        raise DuplicateCategoryName
    return cleaned, normalized, parent


def check_category_name(
    name: str, *, mode: PrivacyMode, flow: str, parent_id: UUID | None, exclude: UUID | None = None,
) -> str:  # fmt: skip
    """Check the admin form using the same rules as the write transaction."""
    _require_private(mode)
    return _category_fields(name, mode=mode, flow=flow, parent_id=parent_id, exclude=exclude)[0]


@transaction.atomic
def create_category(
    *, mode: PrivacyMode, name: str, flow: str, parent_id: UUID | None = None,
) -> Category:  # fmt: skip
    _require_private(mode)
    cleaned, normalized, parent = _category_fields(
        name, mode=mode, flow=flow, parent_id=parent_id, exclude=None
    )
    category = Category(name=cleaned, normalized=normalized, flow=flow, parent=parent)
    try:
        vault.insert_record(category)
    except IntegrityError:
        raise DuplicateCategoryName from None
    return category


@transaction.atomic
def update_category(
    category_id: UUID, *, mode: PrivacyMode, changes: Mapping[str, object]
) -> Category:
    _require_private(mode)
    category = selectors.get_category(category_id, mode=mode)
    if not changes:
        return category
    if changes.keys() - set(CATEGORY_FIELDS):
        raise InvalidCategoryValue
    category.name, category.normalized, category.parent = _category_fields(
        changes.get('name', category.name), mode=mode, flow=category.flow,
        parent_id=changes.get('parent', category.parent_id), exclude=category.pk,
    )  # fmt: skip
    try:
        vault.save_record(category, fields=["name", "normalized", "parent"])
    except IntegrityError:
        raise DuplicateCategoryName from None
    return category


@transaction.atomic
def delete_category(category_id: UUID, *, mode: PrivacyMode) -> None:
    _require_private(mode)
    category = selectors.get_category(category_id, mode=mode)
    try:
        vault.delete_record(category)  # PROTECT is the authoritative child check.
    except ProtectedError:
        raise CategoryInUse from None
