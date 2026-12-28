"""Ledger entry writes and duplicate marks for finance."""

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import TypedDict, cast
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.finance import bank_mails, duplicates, selectors
from apps.finance.models import (
    FIRST_OPENED_ON,
    LAST_OPENED_ON,
    LEDGER_AMOUNT_MESSAGE,
    LEDGER_CATEGORY_MESSAGE,
    LEDGER_DATE_RANGE_MESSAGE,
    LEDGER_TRANSFER_MESSAGE,
    NOTE_MAX_LENGTH,
    WALLET_CLOSED_MESSAGE,
    BankMail,
    Category,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    MailProblem,
    Wallet,
)
from apps.finance.services.wallets import FinanceAmountOutOfRange
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.ids import next_rev
from shared.money import AmountOutOfRange, InvalidAmount, format_amount, parse_amount
from shared.privacy import PrivacyMode

LEDGER_FIELDS = (
    "flow",
    "wallet",
    "amount",
    "category",
    "to_wallet",
    "to_amount",
    "occurred_on",
    "note",
)


class InvalidLedgerValue(vault_reads.VaultError):
    public_message = "Thông tin giao dịch không hợp lệ."


class InvalidLedgerAmount(vault_reads.VaultError):
    public_message = LEDGER_AMOUNT_MESSAGE


class InvalidLedgerCategory(vault_reads.VaultError):
    public_message = LEDGER_CATEGORY_MESSAGE


class InvalidTransfer(vault_reads.VaultError):
    public_message = LEDGER_TRANSFER_MESSAGE


class TransferAmountMismatch(vault_reads.VaultError):
    public_message = (
        "Hai ví cùng tiền tệ nên số tiền nhận phải bằng số tiền chuyển. "
        "Phí chuyển tiền ghi thành một khoản Chi riêng."
    )


class TransferAmountNeeded(vault_reads.VaultError):
    public_message = "Hai ví khác tiền tệ: nhập số tiền ví nhận được."


class LedgerAmountNeeded(vault_reads.VaultError):
    public_message = "Ví mới khác tiền tệ: nhập lại số tiền."


class InvalidLedgerNote(vault_reads.VaultError):
    public_message = "Ghi chú tối đa 200 ký tự."


class InvalidLedgerDate(vault_reads.VaultError):
    public_message = "Ngày giao dịch không được sau hôm nay."


class InvalidLedgerDateRange(vault_reads.VaultError):
    public_message = LEDGER_DATE_RANGE_MESSAGE


class LedgerBeforeWalletStart(vault_reads.VaultError):
    public_message = (
        "Ngày giao dịch không được trước ngày bắt đầu của ví. "
        "Muốn ghi sớm hơn thì sửa ngày bắt đầu của ví."
    )


class WalletClosed(vault_reads.VaultError):
    public_message = WALLET_CLOSED_MESSAGE


class _LedgerValues(TypedDict):
    flow: str
    wallet: Wallet
    amount: int
    category: Category | None
    to_wallet: Wallet | None
    to_amount: int | None
    occurred_on: date
    note: str
    not_duplicate: bool
    remember: bool


def _ledger_id(value: object) -> UUID:
    if not isinstance(value, UUID):
        raise InvalidLedgerValue
    return value


def _ledger_amount(value: object, *, wallet: Wallet) -> int:
    if not isinstance(value, str):
        raise InvalidLedgerValue
    try:
        amount = parse_amount(value, minor_units=wallet.currency.minor_units)
    except InvalidAmount:
        raise InvalidLedgerAmount from None
    except AmountOutOfRange:
        raise FinanceAmountOutOfRange from None
    if amount <= 0:
        raise InvalidLedgerAmount
    return amount


def _require_open_wallets(*wallets: Wallet | None) -> None:
    if any(wallet is not None and wallet.closed for wallet in wallets):
        raise WalletClosed


_UNCHANGED_AMOUNT = object()


def _checked_entry(
    *,
    mode: PrivacyMode,
    now: datetime,
    values: Mapping[str, object],
    previous: LedgerEntry | None = None,
    mail: BankMail | None = None,
) -> _LedgerValues:
    wallet = selectors.get_wallet(_ledger_id(values["wallet"]), mode=mode)
    dest_id, category_id = values["to_wallet"], values["category"]
    to_wallet = None if dest_id is None else selectors.get_wallet(_ledger_id(dest_id), mode=mode)
    category = None if category_id is None else selectors.get_category(_ledger_id(category_id))
    _require_open_wallets(wallet, to_wallet)
    if previous is not None:
        _require_open_wallets(previous.wallet, previous.to_wallet)

    flow = values["flow"]
    if not isinstance(flow, str) or flow not in LedgerFlow.values:
        raise InvalidLedgerValue
    transfer = flow == LedgerFlow.TRANSFER
    if (transfer and category is not None) or (
        not transfer and (category is None or category.flow != flow)
    ):
        raise InvalidLedgerCategory
    to_amount_text = values["to_amount"]
    if (transfer and (to_wallet is None or to_wallet.pk == wallet.pk)) or (
        not transfer and (to_wallet is not None or to_amount_text is not None)
    ):
        raise InvalidTransfer

    amount_text = values["amount"]
    if previous is not None and amount_text is _UNCHANGED_AMOUNT:
        if previous.wallet.currency_id != wallet.currency_id:
            raise LedgerAmountNeeded
        amount_text = format_amount(previous.amount, minor_units=wallet.currency.minor_units)

    amount = _ledger_amount(amount_text, wallet=wallet)
    to_amount = None
    if to_wallet is not None:
        same_currency = wallet.currency_id == to_wallet.currency_id
        if previous is not None and to_amount_text is _UNCHANGED_AMOUNT:
            if same_currency:
                to_amount_text = None
            else:
                # The ledger constraint pairs the stored destination amount and wallet.
                old_wallet = cast(Wallet, previous.to_wallet)
                if previous.wallet.currency_id == old_wallet.currency_id:
                    raise TransferAmountNeeded
                if old_wallet.currency_id != to_wallet.currency_id:
                    raise LedgerAmountNeeded
                to_amount_text = format_amount(
                    cast(int, previous.to_amount), minor_units=to_wallet.currency.minor_units
                )
        if to_amount_text is None:
            if not same_currency:
                raise TransferAmountNeeded
            to_amount = amount
        else:
            to_amount = _ledger_amount(to_amount_text, wallet=to_wallet)
        if same_currency and to_amount != amount:
            raise TransferAmountMismatch

    today = timezone.localdate(now)
    occurred_on = values["occurred_on"]
    if occurred_on is None and previous is None:
        occurred_on = today
    if occurred_on is None:
        raise InvalidLedgerDate
    if not isinstance(occurred_on, date) or isinstance(occurred_on, datetime):
        raise InvalidLedgerValue
    if occurred_on > today:
        raise InvalidLedgerDate
    if not FIRST_OPENED_ON <= occurred_on <= LAST_OPENED_ON:
        raise InvalidLedgerDateRange
    if occurred_on < wallet.opened_on or (
        to_wallet is not None and occurred_on < to_wallet.opened_on
    ):
        raise LedgerBeforeWalletStart
    note = values["note"]
    if not isinstance(note, str):
        raise InvalidLedgerValue
    note = unicodedata.normalize("NFC", note).strip()
    if len(note) > NOTE_MAX_LENGTH:
        raise InvalidLedgerNote
    not_duplicate = False if previous is None else values["not_duplicate"]
    if not isinstance(not_duplicate, bool):
        raise InvalidLedgerValue
    if previous is not None and (
        flow != previous.flow
        or wallet.pk != previous.wallet_id
        or amount != previous.amount
        or (to_wallet.pk if to_wallet is not None else None) != previous.to_wallet_id
        or to_amount != previous.to_amount
        or occurred_on != previous.occurred_on
    ):
        not_duplicate = False
    raw_remember = values.get("remember", False) if previous is None else values["remember"]
    if not isinstance(raw_remember, bool):
        raise InvalidLedgerValue
    effective_mail = mail if previous is None else previous.mail
    if raw_remember and effective_mail is None:
        raise InvalidLedgerValue
    remember = (
        False
        if effective_mail is not None
        and (
            effective_mail.problem != MailProblem.NONE
            or bank_mails.is_momo_transfer(effective_mail.kind, effective_mail.payee)
        )
        else raw_remember
    )
    return {
        "flow": flow, "wallet": wallet, "amount": amount, "category": category,
        "to_wallet": to_wallet, "to_amount": to_amount, "occurred_on": occurred_on, "note": note,
        "not_duplicate": not_duplicate, "remember": remember,
    }  # fmt: skip


def _merged_entry(entry: LedgerEntry, changes: Mapping[str, object]) -> Mapping[str, object]:
    if changes.keys() - {*LEDGER_FIELDS, "not_duplicate", "remember"}:
        raise InvalidLedgerValue
    if "remember" in changes and entry.mail_id is None:
        raise InvalidLedgerValue
    return {
        "flow": entry.flow, "wallet": entry.wallet_id, "amount": _UNCHANGED_AMOUNT,
        "category": entry.category_id, "to_wallet": entry.to_wallet_id,
        "to_amount": _UNCHANGED_AMOUNT if entry.to_amount is not None else None,
        "occurred_on": entry.occurred_on, "note": entry.note,
        "not_duplicate": entry.not_duplicate,
        "remember": entry.remember if entry.mail_id is not None else False,
        **changes,
    }  # fmt: skip


def checked_entry_values(
    *,
    mode: PrivacyMode,
    now: datetime,
    values: Mapping[str, object],
    mail: BankMail | None = None,
) -> _LedgerValues:
    """Validate new ledger entry values and return them in stored units (for mail entry_rev)."""
    return _checked_entry(mode=mode, now=now, values=values, mail=mail)


def check_ledger_entry(
    *, mode: PrivacyMode, now: datetime, values: Mapping[str, object], entry_id: UUID | None = None
) -> None:
    """Validate the admin form with the same rules as the write transaction."""
    if entry_id is None:
        _checked_entry(mode=mode, now=now, values=values)
    elif values:
        entry = selectors.get_ledger_entry(entry_id, mode=mode)
        _checked_entry(mode=mode, now=now, values=_merged_entry(entry, values), previous=entry)


@transaction.atomic
def create_entry_from(
    *, mode: PrivacyMode, now: datetime, flow: LedgerFlow, wallet_id: UUID, amount: str,
    category_id: UUID | None = None, to_wallet_id: UUID | None = None, to_amount: str | None = None,
    occurred_on: date | None = None, note: str = "", source: LedgerSource = LedgerSource.MANUAL,
    mail: BankMail | None = None, remember: bool = False, entry_id: UUID | None = None,
    rev: UUID | None = None,
) -> LedgerEntry:  # fmt: skip
    fields = _checked_entry(mode=mode, now=now, values={
        "flow": flow, "wallet": wallet_id, "amount": amount, "category": category_id,
        "to_wallet": to_wallet_id, "to_amount": to_amount, "occurred_on": occurred_on, "note": note,
        "remember": remember,
    }, mail=mail)  # fmt: skip
    if entry_id is not None:
        entry = LedgerEntry(id=entry_id, **fields, source=source, mail=mail)
    else:
        entry = LedgerEntry(**fields, source=source, mail=mail)
    if mail is not None and rev is not None:
        vault.insert_worked_out(entry, rev=rev)
    else:
        vault.insert_record(entry, rev=rev)
    return entry


@transaction.atomic
def create_ledger_entry(
    *, mode: PrivacyMode, now: datetime, flow: LedgerFlow, wallet_id: UUID, amount: str,
    category_id: UUID | None = None, to_wallet_id: UUID | None = None, to_amount: str | None = None,
    occurred_on: date | None = None, note: str = "",
) -> LedgerEntry:  # fmt: skip
    return create_entry_from(
        mode=mode, now=now, flow=flow, wallet_id=wallet_id, amount=amount,
        category_id=category_id, to_wallet_id=to_wallet_id, to_amount=to_amount,
        occurred_on=occurred_on, note=note, source=LedgerSource.MANUAL,
    )  # fmt: skip


@transaction.atomic
def update_ledger_entry(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> LedgerEntry:
    entry = selectors.get_ledger_entry(entry_id, mode=mode)
    if not changes:
        return entry
    fields = _checked_entry(
        mode=mode, now=now, values=_merged_entry(entry, changes), previous=entry
    )
    changed_fields = set(changes)
    if fields["to_amount"] != entry.to_amount:
        changed_fields.add("to_amount")
    if fields["not_duplicate"] != entry.not_duplicate:
        changed_fields.add("not_duplicate")
    if fields["remember"] != entry.remember:
        changed_fields.add("remember")
    for key, value in fields.items():
        if key in changed_fields:
            setattr(entry, key, value)
    vault.save_record(entry, fields=changed_fields)
    return entry


@transaction.atomic
def mark_not_duplicates(entry_ids: Sequence[UUID], *, mode: PrivacyMode) -> list[LedgerEntry]:
    unique_ids = list(dict.fromkeys(entry_ids))
    entries = [selectors.get_ledger_entry(entry_id, mode=mode) for entry_id in unique_ids]
    for entry in entries:
        if not entry.not_duplicate:
            entry.not_duplicate = True
            vault.save_record(
                entry,
                fields=("not_duplicate",),
                rev=next_rev(entry.rev, "not_duplicate"),
            )
    return entries


def check_ledger_delete(entry: LedgerEntry) -> None:
    _require_open_wallets(entry.wallet, entry.to_wallet)


@transaction.atomic
def delete_ledger_entry(entry_id: UUID, *, mode: PrivacyMode) -> None:
    """Delete a ledger entry and bump each matching row so different deletes clash on sync.

    A conflict too many is accepted here; a lost transaction is not.
    """
    entry = selectors.get_ledger_entry(entry_id, mode=mode)
    check_ledger_delete(entry)
    partners = duplicates.direct_duplicates(entry, mode=mode)
    vault.delete_record(entry)
    change = f"kept_duplicate:{entry_id}"
    for row in partners:
        vault.save_record(row, fields=(), rev=next_rev(row.rev, change))
