"""Wallet writes for finance."""

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import cast
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.finance import selectors
from apps.finance.models import (
    AMOUNT_LIMIT_MESSAGE,
    FIRST_OPENED_ON,
    LAST_OPENED_ON,
    MAIL_TAILS_MAX_LENGTH,
    MAIL_TAILS_MESSAGE,
    WALLET_DATE_RANGE_MESSAGE,
    Wallet,
    WalletType,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Currency
from shared.money import AmountOutOfRange, InvalidAmount, parse_amount
from shared.privacy import PrivacyMode

WALLET_FIELDS = (
    "wallet_type",
    "currency",
    "opening_balance",
    "opened_on",
    "closed",
    "note",
    "mail_tails",
)


class InvalidWalletValue(vault_reads.VaultError):
    public_message = "Thông tin ví không hợp lệ."


class InvalidMailTails(vault_reads.VaultError):
    public_message = MAIL_TAILS_MESSAGE


class InvalidWalletDate(vault_reads.VaultError):
    public_message = WALLET_DATE_RANGE_MESSAGE


class WalletDateAfterToday(vault_reads.VaultError):
    public_message = "Ngày bắt đầu không được sau hôm nay."


class InvalidWalletAmount(vault_reads.VaultError):
    public_message = (
        "Số tiền chỉ gồm chữ số, dấu trừ nếu âm và dấu chấm trước phần lẻ, "
        "ví dụ 1500000 hoặc -12.34. Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ."
    )


class FinanceAmountOutOfRange(vault_reads.VaultError):
    public_message = AMOUNT_LIMIT_MESSAGE


class WalletCurrencyFixed(vault_reads.VaultError):
    public_message = (
        "Tiền tệ của ví không đổi được sau khi thêm ví. "
        "Hãy thêm ví mới với tiền tệ đúng; ví chưa có giao dịch thì xóa được."
    )


class WalletHasEntries(vault_reads.VaultError):
    public_message = (
        "Ví đã có giao dịch nên không xóa được, vì số dư các ví khác sẽ sai. "
        'Không dùng nữa thì đánh dấu "Đã đóng" ở ví.'
    )


class WalletHasRepeats(vault_reads.VaultError):
    public_message = (
        "Ví đang dùng cho khoản lặp lại nên không xóa được. "
        "Sửa khoản đó để chọn ví khác, hoặc xóa khoản đó trước."
    )


class WalletStartAfterEntries(vault_reads.VaultError):
    public_message = (
        "Ví có giao dịch trước ngày này: chọn ngày bắt đầu không sau giao dịch đầu tiên của ví."
    )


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
        raise FinanceAmountOutOfRange from None


def check_opened_on(value: object, *, now: datetime) -> date:
    """Validate a supplied opening date for both the write service and admin."""
    if (
        not isinstance(value, date)
        or isinstance(value, datetime)
        or not FIRST_OPENED_ON <= value <= LAST_OPENED_ON
    ):
        raise InvalidWalletDate
    if value > timezone.localdate(now):
        raise WalletDateAfterToday
    return value


def _opened_on_or_today(value: object, *, now: datetime) -> date:
    return check_opened_on(timezone.localdate(now) if value is None else value, now=now)


def _wallet_type(value: object) -> WalletType:
    if not isinstance(value, str) or value not in WalletType.values:
        raise InvalidWalletValue
    return WalletType(value)


def _wallet_note(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidWalletValue
    return unicodedata.normalize("NFC", value).strip()


def check_mail_tails(value: object) -> str:
    """Validate and normalize comma-separated card/account tails ('6789, 4321, momo')."""
    if not isinstance(value, str):
        raise InvalidMailTails
    cleaned = unicodedata.normalize("NFC", value).strip()
    if not cleaned:
        return ""
    tails: list[str] = []
    for raw in cleaned.split(","):
        tail = raw.strip().lower()
        is_four_digits = len(tail) == 4 and tail.isascii() and tail.isdigit()
        if not (is_four_digits or tail == "momo"):
            raise InvalidMailTails
        tails.append(tail)
    normalized = ", ".join(dict.fromkeys(tails))
    if len(normalized) > MAIL_TAILS_MAX_LENGTH:
        raise InvalidMailTails
    return normalized


@transaction.atomic
def create_wallet(
    *, mode: PrivacyMode, now: datetime, names: Sequence[vault.NewName], wallet_type: WalletType,
    currency_id: UUID, opening_balance: str, opened_on: date | None = None, note: str = "",
    mail_tails: str = "",
) -> Wallet:  # fmt: skip
    currency = _currency(currency_id, mode=mode)
    entry_id = vault.create_named_entry(
        Wallet, mode=mode, now=now, names=names, wallet_type=_wallet_type(wallet_type),
        currency=currency,
        opening_balance=check_opening_balance(opening_balance, currency=currency),
        opened_on=_opened_on_or_today(opened_on, now=now),
        note=_wallet_note(note),
        mail_tails=check_mail_tails(mail_tails),
    )  # fmt: skip
    return selectors.get_wallet(entry_id, mode=mode)


def check_wallet_delete(wallet_id: UUID) -> None:
    if selectors.wallet_has_entries(wallet_id):
        raise WalletHasEntries
    if selectors.wallet_has_repeats(wallet_id):
        raise WalletHasRepeats


def check_wallet_entry_guards(wallet: Wallet, *, currency_id: UUID, opened_on: date) -> None:
    if currency_id != wallet.currency_id:
        raise WalletCurrencyFixed
    if opened_on == wallet.opened_on:
        return
    earliest = selectors.wallet_entry_dates(wallet.pk)
    if earliest is not None and opened_on > earliest:
        raise WalletStartAfterEntries


@transaction.atomic
def update_wallet(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Wallet:
    wallet = selectors.get_wallet(entry_id, mode=mode)
    if not changes:
        return wallet
    if changes.keys() - set(WALLET_FIELDS):
        raise InvalidWalletValue
    currency = (
        _currency(changes["currency"], mode=mode) if "currency" in changes else wallet.currency
    )
    if "opened_on" in changes:
        raw_opened_on = changes["opened_on"]
        opened_on = (
            wallet.opened_on
            if raw_opened_on == wallet.opened_on
            else check_opened_on(raw_opened_on, now=now)
        )
    else:
        opened_on = wallet.opened_on
    check_wallet_entry_guards(wallet, currency_id=currency.pk, opened_on=opened_on)
    fields = list(changes)
    if "opening_balance" in changes:
        wallet.opening_balance = check_opening_balance(
            changes["opening_balance"], currency=wallet.currency
        )
    if "wallet_type" in changes:
        wallet.wallet_type = _wallet_type(changes["wallet_type"])
    if "opened_on" in changes:
        wallet.opened_on = opened_on
    if "closed" in changes:
        closed = changes["closed"]
        if not isinstance(closed, bool):
            raise InvalidWalletValue
        wallet.closed = closed
    if "note" in changes:
        wallet.note = _wallet_note(changes["note"])
    if "mail_tails" in changes:
        wallet.mail_tails = check_mail_tails(changes["mail_tails"])
    vault.save_with_stamp(wallet, now=now, fields=fields)
    return selectors.get_wallet(wallet.pk, mode=mode)
