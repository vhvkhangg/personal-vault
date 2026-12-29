"""Shared labels for the finance admin, conflict comparison and Markdown export."""

from collections.abc import Mapping
from datetime import date
from typing import Protocol

from django.utils import timezone

from apps.finance.models import (
    WALLET_CLOSED_MESSAGE,
    BankMail,
    BankMailKind,
    Category,
    LedgerEntry,
    Recurring,
    WaitingReason,
)
from shared.money import AmountOutOfRange, InvalidAmount, display_amount, display_rate, parse_amount


class WaitingMailDisplay(Protocol):
    @property
    def reason(self) -> WaitingReason | None: ...
    @property
    def announced_before(self) -> date | None: ...
    @property
    def amount(self) -> int | None: ...
    @property
    def mail(self) -> BankMail: ...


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


def bank_mail_kind_prefix(kind: BankMailKind | str) -> str:
    if kind in (BankMailKind.MB_TRANSFER, BankMailKind.MB_CARD):
        return "Thư MB"
    if kind == BankMailKind.MOMO:
        return "Thư MoMo"
    return "Thư ngân hàng"


def bank_mail_conflict_name(mail: BankMail, *, payee_display: str) -> str:
    moment = mail.occurred_at if mail.occurred_at is not None else mail.sent_at
    day = timezone.localdate(moment)
    base = f"{bank_mail_kind_prefix(mail.kind)} ngày {day:%d/%m/%Y}"
    return f"{base} · {payee_display}" if payee_display else base


def bank_mail_source_text(mail: BankMail) -> str:
    """Read-only source text shown on a transaction's change page ('thư MB ngày 25/12/2026')."""
    moment = mail.occurred_at if mail.occurred_at is not None else mail.sent_at
    day = timezone.localdate(moment)
    prefix = bank_mail_kind_prefix(mail.kind)
    return f"thư{prefix.removeprefix('Thư')} ngày {day:%d/%m/%Y}"


def unknown_tail_question(tail: str, kind: BankMailKind | str) -> str:
    """Question shown above the review table for an unknown card/account tail."""
    match kind:
        case BankMailKind.MB_CARD:
            label = "thẻ MB"
        case BankMailKind.MB_TRANSFER:
            label = "tài khoản MB"
        case BankMailKind.MOMO:
            label = "ví MoMo"
        case _:
            label = "thư ngân hàng"
    return f"Số cuối {tail} ({label}) là ví nào?"


def mail_amount_display(
    amount_text: str, currency_code: str, *, minor_units: Mapping[str, int]
) -> str:
    """Display the amount read from a mail ('45 000 VND', '12.34 USD'), or '' when unread."""
    if not amount_text:
        return ""
    units = minor_units.get(currency_code)
    if units is not None:
        try:
            parsed = parse_amount(amount_text, minor_units=units)
        except InvalidAmount, AmountOutOfRange:
            pass
        else:
            formatted = display_amount(parsed, minor_units=units)
            return f"{formatted} {currency_code}" if currency_code else formatted
    return f"{amount_text} {currency_code}".strip()


def waiting_reason_text(row: WaitingMailDisplay) -> str:
    """Vietnamese explanation shown for a waiting bank mail row."""
    match row.reason:
        case None:
            return ""
        case WaitingReason.CHECK_FAILED:
            return "Không chắc thư này do ngân hàng gửi. Mở thư kiểm tra trước khi ghi."
        case WaitingReason.NOT_READ:
            return (
                "App không đọc được thư này. Bấm “Mở thư”, rồi “Sửa rồi ghi” để tự điền, "
                "hoặc “Bỏ qua”."
            )
        case WaitingReason.ANNOUNCED_BEFORE:
            day_text = (
                f"{row.announced_before:%d/%m/%Y}" if row.announced_before is not None else ""
            )
            return f"Có thể khoản này đã được báo ở thư ngày {day_text}. Trùng thì bấm “Bỏ qua”."
        case WaitingReason.MOMO_OTHER_SOURCE:
            return (
                f"Trả bằng “{row.mail.paid_from}”, không phải Ví MoMo: chọn ví. "
                "MB cũng báo khoản này thì chỉ ghi một thư."
            )
        case WaitingReason.UNKNOWN_TAIL:
            return f"Chọn ví cho số cuối {row.mail.tail} ở trên trước."
        case WaitingReason.SHARED_TAIL:
            return "Hai ví cùng số cuối này: chọn ví."
        case WaitingReason.CLOSED_WALLET:
            return WALLET_CLOSED_MESSAGE
        case WaitingReason.BEFORE_WALLET_START:
            return (
                "Trước ngày bắt đầu của ví: số dư đầu có thể đã tính khoản này. "
                "Đúng vậy thì bấm “Bỏ qua”."
            )
        case WaitingReason.FOREIGN_AMOUNT:
            if row.amount is not None:
                return "Ước tính từ lần trước: sửa theo số ngân hàng đã trừ."
            return "Nhập số tiền ngân hàng đã trừ."


def ledger_rate(entry: LedgerEntry) -> str:
    if entry.to_wallet is None or entry.to_amount is None:
        return ""
    source, destination = entry.wallet.currency, entry.to_wallet.currency
    return display_rate(
        amount=entry.amount, minor_units=source.minor_units, code=source.code,
        to_amount=entry.to_amount, to_minor_units=destination.minor_units, to_code=destination.code,
    )  # fmt: skip
