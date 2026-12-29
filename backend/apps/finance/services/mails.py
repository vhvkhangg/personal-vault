"""Bank mail writes: ingesting raw mails, entering transactions, skipping, reopening and tails."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import cast
from uuid import UUID

from django.db import transaction

from apps.finance import bank_mails, displays, selectors
from apps.finance import mails as mail_reads
from apps.finance.adapters import RawMail
from apps.finance.models import (
    BankMail,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    MailProblem,
    MailState,
    Wallet,
)
from apps.finance.services.ledger import (
    LEDGER_FIELDS,
    InvalidLedgerAmount,
    InvalidLedgerValue,
    WalletClosed,
    checked_entry_values,
    create_entry_from,
)
from apps.finance.services.wallets import update_wallet
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode

logger = logging.getLogger(__name__)

_HEX_DIGITS = frozenset("0123456789abcdef")
_MESSAGE_ID_MAX_LENGTH = 64
_MAILBOX_HASH_LENGTH = 64


class InvalidMailValue(vault_reads.VaultError):
    public_message = "Thông tin thư ngân hàng không hợp lệ."


class MailChangedMeanwhile(vault_reads.VaultError):
    public_message = (
        "Khoản này đã thay đổi hoặc được xử lý ở nơi khác (đồng bộ hoặc tab khác) "
        "nên chưa ghi gì. Đây là danh sách mới nhất."
    )


class BankMailReopenOnly(vault_reads.VaultError):
    public_message = "Muốn ghi lại khoản này thì bấm “Đưa lại” ở trang “Thư ngân hàng”."


class MailWalletRequired(vault_reads.VaultError):
    public_message = "Chọn ví trước khi ghi."


class MailOtherCurrency(vault_reads.VaultError):
    public_message = (
        "Ví này dùng tiền tệ khác với thư: bấm “Sửa rồi ghi” để nhập số tiền ví đã trừ."
    )

    def __init__(self, *, wallet_currency: str, mail_currency: str) -> None:
        self.wallet_currency = wallet_currency
        self.mail_currency = mail_currency
        self.public_message = (
            f"Ví này dùng {wallet_currency}, còn thư ghi {mail_currency}: "
            "bấm “Sửa rồi ghi” để nhập số tiền ví đã trừ."
        )
        super().__init__(self.public_message)


class MailForeignAmountUnchanged(vault_reads.VaultError):
    public_message = "Thư ghi tiền tệ khác với ví này: nhập số tiền ví đã trừ."

    def __init__(self, *, mail_amount: str, wallet_currency: str) -> None:
        self.mail_amount = mail_amount
        self.wallet_currency = wallet_currency
        self.public_message = (
            f"Thư ghi {mail_amount}, còn ví này dùng {wallet_currency}: nhập số tiền ví đã trừ."
        )
        super().__init__(self.public_message)


def check_mail_amount(
    mail: BankMail,
    *,
    wallet: Wallet,
    amount: str,
    mode: PrivacyMode,
) -> None:
    """Refuse entering a mail's raw foreign figure unchanged into a wallet of another currency."""
    if (
        mail.currency_code
        and mail.amount_text
        and wallet.currency.code != mail.currency_code
        and amount.strip() == mail.amount_text
    ):
        minor_units = {c.code: c.minor_units for c in selectors.currency_options(mode=mode)}
        shown = displays.mail_amount_display(
            mail.amount_text, mail.currency_code, minor_units=minor_units
        )
        raise MailForeignAmountUnchanged(
            mail_amount=shown,
            wallet_currency=wallet.currency.code,
        )


@dataclass(frozen=True, slots=True)
class TakenMails:
    entered: int
    waiting: int


def _check_mailbox(mailbox: object) -> str:
    if not isinstance(mailbox, str):
        raise InvalidMailValue
    cleaned = mailbox.strip().lower()
    if len(cleaned) != _MAILBOX_HASH_LENGTH or any(ch not in _HEX_DIGITS for ch in cleaned):
        raise InvalidMailValue
    return cleaned


def _check_raw_mail(raw: RawMail) -> tuple[str, datetime]:
    msg_id = raw.message_id
    if (
        not isinstance(msg_id, str)
        or not 1 <= len(msg_id) <= _MESSAGE_ID_MAX_LENGTH
        or not msg_id.isascii()
        or not msg_id.isalnum()
    ):
        raise InvalidMailValue
    if not isinstance(raw.sent_at, datetime) or raw.sent_at.tzinfo is None:
        raise InvalidMailValue
    try:
        raw.sent_at.astimezone(UTC)
    except OverflowError:
        raise InvalidMailValue from None
    if not isinstance(raw.data, bytes):
        raise InvalidMailValue
    return msg_id, raw.sent_at


def _require_waiting_mail(
    mail_pk: UUID,
    *,
    mode: PrivacyMode,
    expected_state: str | None,
) -> BankMail:
    mail = mail_reads.get_mail(mail_pk, mode=mode)
    if mail.state != MailState.WAITING or selectors.mail_ids_with_entries((mail.pk,)):
        raise MailChangedMeanwhile
    if expected_state is not None:
        current = mail_reads.waiting_row_state(mail.pk, mode=mode)
        if current is None or current != expected_state:
            raise MailChangedMeanwhile
    return mail


def _settle_mail(mail: BankMail) -> BankMail:
    mail.state = MailState.SETTLED
    vault.save_record(
        mail,
        fields=("state",),
        rev=mail_reads.mail_rev(mail.rev, state=MailState.SETTLED, round=mail.round),
    )
    return mail


@transaction.atomic
def enter_mail(
    mail_pk: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    values: Mapping[str, object],
    remember: bool = False,
    expected_state: str | None = None,
) -> LedgerEntry:
    """Create a transaction from a waiting mail and mark the mail settled in one transaction."""
    mail = _require_waiting_mail(mail_pk, mode=mode, expected_state=expected_state)
    if not isinstance(remember, bool):
        raise InvalidMailValue
    if values.keys() - set(LEDGER_FIELDS):
        raise InvalidLedgerValue

    match = mail_reads.wallet_for(mail, mode=mode)
    merged: dict[str, object] = {
        "flow": values.get("flow"),
        "wallet": match.wallet.pk if match.wallet is not None else None,
        "amount": mail.amount_text,
        "category": None,
        "to_wallet": None,
        "to_amount": None,
        "occurred_on": mail_reads.mail_day(mail),
        "note": bank_mails.mail_note(mail.kind, mail.payee, mail.content),
    }
    amount_in_values = "amount" in values
    raw_given_amount = values.get("amount") if amount_in_values else None
    merged.update(values)

    wallet_id = merged["wallet"]
    if wallet_id is None:
        raise MailWalletRequired
    if not isinstance(wallet_id, UUID):
        raise InvalidLedgerValue
    chosen_wallet = selectors.get_wallet(wallet_id, mode=mode)
    if chosen_wallet.closed:
        raise WalletClosed

    other_currency = bool(mail.currency_code) and chosen_wallet.currency.code != mail.currency_code
    amount_missing = not amount_in_values or raw_given_amount is None
    amount_blank = isinstance(raw_given_amount, str) and not raw_given_amount.strip()
    if other_currency:
        chosen_differs = match.wallet is None or chosen_wallet.pk != match.wallet.pk
        if amount_missing or (amount_blank and chosen_differs):
            raise MailOtherCurrency(
                wallet_currency=chosen_wallet.currency.code,
                mail_currency=mail.currency_code,
            )
    elif amount_missing:
        merged["amount"] = mail.amount_text

    amount_val = merged["amount"]
    if amount_val is None or (isinstance(amount_val, str) and not amount_val.strip()):
        raise InvalidLedgerAmount
    if not isinstance(amount_val, str):
        raise InvalidLedgerValue
    check_mail_amount(mail, wallet=chosen_wallet, amount=amount_val, mode=mode)

    flow_val = merged["flow"]
    if not isinstance(flow_val, str) or flow_val not in LedgerFlow.values:
        raise InvalidLedgerValue

    effective_remember = remember if mail_reads.can_teach(mail) else False

    eid = mail_reads.entry_id(mail)
    checked = checked_entry_values(
        mode=mode,
        now=now,
        values={**merged, "remember": effective_remember},
        mail=mail,
    )
    computed_rev = mail_reads.entry_rev(eid, {**checked, "mail": mail.pk})
    entry = create_entry_from(
        mode=mode,
        now=now,
        flow=LedgerFlow(flow_val),
        wallet_id=wallet_id,
        amount=amount_val,
        category_id=cast(UUID | None, merged["category"]),
        to_wallet_id=cast(UUID | None, merged["to_wallet"]),
        to_amount=cast(str | None, merged["to_amount"]),
        occurred_on=cast(date | None, merged["occurred_on"]),
        note=cast(str, merged["note"]),
        source=LedgerSource.MAIL,
        mail=mail,
        remember=effective_remember,
        entry_id=eid,
        rev=computed_rev,
    )
    _settle_mail(mail)
    return entry


@transaction.atomic
def skip_mail(
    mail_pk: UUID,
    *,
    mode: PrivacyMode,
    expected_state: str | None = None,
) -> BankMail:
    """Mark a waiting mail settled without creating a transaction."""
    mail = _require_waiting_mail(mail_pk, mode=mode, expected_state=expected_state)
    return _settle_mail(mail)


@transaction.atomic
def reopen_mail(
    mail_pk: UUID,
    *,
    mode: PrivacyMode,
    expected_state: str | None = None,
) -> BankMail:
    """Bring a settled mail without a transaction back to waiting with `round + 1`."""
    mail = mail_reads.get_mail(mail_pk, mode=mode)
    if mail.state != MailState.SETTLED or selectors.mail_ids_with_entries((mail.pk,)):
        raise MailChangedMeanwhile
    if expected_state is not None and expected_state != mail_reads.settled_mail_state(mail):
        raise MailChangedMeanwhile
    mail.state = MailState.WAITING
    mail.round += 1
    vault.save_record(
        mail,
        fields=("state", "round"),
        rev=mail_reads.mail_rev(mail.rev, state=MailState.WAITING, round=mail.round),
    )
    return mail


@transaction.atomic
def set_mail_tail(
    wallet_id: UUID,
    tail: str,
    *,
    mode: PrivacyMode,
    now: datetime,
) -> Wallet:
    """Attach an unknown tail from a waiting `problem=NONE` mail to an open wallet."""
    cleaned_tail = tail.strip().lower() if isinstance(tail, str) else ""
    if cleaned_tail not in mail_reads.unknown_waiting_tails(mode=mode):
        raise MailChangedMeanwhile
    wallet = selectors.get_wallet(wallet_id, mode=mode)
    if wallet.closed:
        raise WalletClosed
    existing = mail_reads.parse_mail_tails(wallet.mail_tails)
    joined = ", ".join((*existing, cleaned_tail))
    return update_wallet(wallet.pk, mode=mode, now=now, changes={"mail_tails": joined})


def take_mails(
    raws: Sequence[RawMail],
    *,
    mailbox: str,
    now: datetime,
) -> TakenMails:
    """Read raw bank mails in PUBLIC mode, persist each in its own transaction, and auto-enter
    those whose wallet, currency, remembered choice and uniqueness checks all pass."""
    checked_mailbox = _check_mailbox(mailbox)
    mode = PrivacyMode.PUBLIC
    minor_units = {c.code: c.minor_units for c in selectors.currency_options(mode=mode)}
    entered = 0
    waiting = 0

    for raw in raws:
        with transaction.atomic():
            msg_id, sent_at = _check_raw_mail(raw)
            mid = mail_reads.mail_id(msg_id)
            if selectors.bank_mail_exists(mail_id=mid, message_id=msg_id):
                continue

            parsed = bank_mails.read_mail(raw.data, minor_units=minor_units)
            if parsed.is_other:
                other_mail = BankMail(
                    id=mid,
                    kind=parsed.kind,
                    message_id=msg_id,
                    mailbox=checked_mailbox,
                    sent_at=sent_at,
                    subject=parsed.subject,
                    problem=MailProblem.NONE,
                    state=MailState.OTHER,
                    round=0,
                )
                vault.insert_worked_out(other_mail, rev=mail_reads.initial_mail_rev(other_mail))
                continue

            mail = BankMail(
                id=mid,
                kind=parsed.kind,
                message_id=msg_id,
                mailbox=checked_mailbox,
                sent_at=sent_at,
                occurred_at=parsed.occurred_at,
                amount_text=parsed.amount_text,
                currency_code=parsed.currency_code,
                payee=parsed.payee,
                content=parsed.content,
                reference=parsed.reference,
                tail=parsed.tail,
                paid_from=parsed.paid_from,
                subject="",
                problem=parsed.problem,
                state=MailState.WAITING,
                round=0,
            )
            vault.insert_worked_out(mail, rev=mail_reads.initial_mail_rev(mail))

            if not mail_reads.can_teach(mail):
                waiting += 1
                continue
            match = mail_reads.wallet_for(mail, mode=mode)
            if (
                match.wallet is None
                or match.wallet.currency.code != mail.currency_code
                or mail_reads.has_handled_notice(mail, mode=mode)
            ):
                waiting += 1
                continue
            choice = mail_reads.last_choice(mail, mode=mode)
            if choice is None or not choice.remember:
                waiting += 1
                continue

            try:
                with transaction.atomic():
                    enter_mail(
                        mail.pk,
                        mode=mode,
                        now=now,
                        values={
                            "flow": choice.flow,
                            "wallet": match.wallet.pk,
                            "amount": mail.amount_text,
                            "category": choice.category_id,
                            "to_wallet": choice.to_wallet_id,
                            "to_amount": None,
                            "occurred_on": mail_reads.mail_day(mail),
                            "note": bank_mails.mail_note(mail.kind, mail.payee, mail.content),
                        },
                        remember=True,
                        expected_state=None,
                    )
            except vault_reads.VaultError:
                waiting += 1
            else:
                entered += 1

    logger.info("bank mails taken: entered=%d waiting=%d", entered, waiting)
    return TakenMails(entered=entered, waiting=waiting)
