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
    DUPLICATE_CATEGORY_MESSAGE,
    FIRST_OPENED_ON,
    LAST_OPENED_ON,
    WALLET_AMOUNT_LIMIT_MESSAGE,
    WALLET_DATE_RANGE_MESSAGE,
    Category,
    CategoryFlow,
    Wallet,
    WalletType,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Currency
from shared.money import AMOUNT_LIMIT, AmountOutOfRange, InvalidAmount, parse_amount
from shared.privacy import PrivacyMode

WALLET_FIELDS = ("wallet_type", "currency", "opening_balance", "opened_on", "closed", "note")
CATEGORY_FIELDS = ("name", "parent")


class FinanceNeedsPrivateMode(vault_reads.VaultError):
    public_message = "Mở khóa chế độ riêng tư (PIN) để dùng phần Tài chính."


class InvalidWalletValue(vault_reads.VaultError):
    public_message = "Thông tin ví không hợp lệ."


class InvalidWalletDate(vault_reads.VaultError):
    public_message = WALLET_DATE_RANGE_MESSAGE


class InvalidWalletAmount(vault_reads.VaultError):
    public_message = (
        "Số tiền chỉ gồm chữ số, dấu trừ nếu âm và dấu chấm trước phần lẻ, "
        "ví dụ 1500000 hoặc -12.34. Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ."
    )


class WalletAmountOutOfRange(vault_reads.VaultError):
    public_message = WALLET_AMOUNT_LIMIT_MESSAGE


class CurrencyChangeLosesDecimals(vault_reads.VaultError):
    public_message = (
        "Số dư đầu có phần lẻ mà tiền tệ mới không có. Nhập lại số dư đầu khi đổi tiền tệ."
    )


class InvalidCategoryValue(vault_reads.VaultError):
    public_message = "Thông tin danh mục không hợp lệ."


class InvalidCategoryName(vault_reads.VaultError):
    public_message = "Tên danh mục cần ít nhất một chữ hoặc số, tối đa 50 ký tự."


class DuplicateCategoryName(vault_reads.VaultError):
    public_message = DUPLICATE_CATEGORY_MESSAGE


class InvalidCategoryParent(vault_reads.VaultError):
    public_message = (
        "Danh mục cha phải là danh mục cấp trên cùng loại Thu/Chi; "
        "danh mục đang có danh mục con thì không chuyển vào danh mục khác."
    )


class CategoryInUse(vault_reads.VaultError):
    public_message = "Danh mục còn danh mục con: chuyển hoặc xóa các danh mục con trước."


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


def check_opening_balance(value: object, *, currency: Currency) -> int:
    """Validate typed decimal text and return the balance in minor units."""
    if not isinstance(value, str):
        raise InvalidWalletAmount
    try:
        return parse_amount(value, minor_units=currency.minor_units)
    except InvalidAmount:
        raise InvalidWalletAmount from None
    except AmountOutOfRange:
        raise WalletAmountOutOfRange from None


def check_currency_change(value: int, *, old_currency: Currency, new_currency: Currency) -> int:
    """Return the same balance in the new currency's minor units."""
    difference = new_currency.minor_units - old_currency.minor_units
    if difference < 0:
        divisor: int = 10**-difference
        value, remainder = divmod(value, divisor)
        if remainder:
            raise CurrencyChangeLosesDecimals
    else:
        scale: int = 10**difference
        value *= scale
    if abs(value) >= AMOUNT_LIMIT:
        raise WalletAmountOutOfRange
    return value


def check_opened_on(value: object) -> date:
    """Validate a supplied opening date for both the write service and admin."""
    if (
        not isinstance(value, date)
        or isinstance(value, datetime)
        or not FIRST_OPENED_ON <= value <= LAST_OPENED_ON
    ):
        raise InvalidWalletDate
    return value


def _opened_on_or_today(value: object, *, now: datetime) -> date:
    return check_opened_on(timezone.localdate(now) if value is None else value)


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
        opening_balance=check_opening_balance(opening_balance, currency=currency),
        opened_on=_opened_on_or_today(opened_on, now=now),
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
        wallet.opening_balance = check_opening_balance(
            changes["opening_balance"], currency=wallet.currency
        )
    elif wallet.currency_id != old_currency.pk:
        wallet.opening_balance = check_currency_change(
            wallet.opening_balance, old_currency=old_currency, new_currency=wallet.currency
        )
        fields.append("opening_balance")
    if "wallet_type" in changes:
        wallet.wallet_type = _wallet_type(changes["wallet_type"])
    if "opened_on" in changes:
        wallet.opened_on = check_opened_on(changes["opened_on"])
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
