from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import cast
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from apps.finance import displays
from apps.finance.budgets import BudgetLine, BudgetPage, BudgetState, BudgetTotal
from apps.finance.checks import CheckDetail, CheckResult, CheckState, HintReason
from apps.finance.mails import OtherMailRow, SkippedMailRow, WaitingMailRow
from apps.finance.models import (
    BankMailKind,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    MailProblem,
    MailState,
    Recurring,
    RepeatUnit,
    TurnState,
    WaitingReason,
    Wallet,
    WalletType,
)
from apps.finance.periods import PeriodKind
from apps.finance.recurring import ComingRow, ReviewRow, TurnHistoryRow
from apps.finance.reports import CategoryLine, CurrencyBlock, PeriodTotals, Report, WalletLine
from apps.finance.services import ConnectionState
from apps.vault.schemas import EntryOut, EntryTagOut, NameIn, NameOut
from shared.api_date import ApiDate
from shared.money import format_amount


class ReportFilters(Schema):
    kind: PeriodKind = PeriodKind.MONTH
    date: str | None = None
    month: str | None = None
    from_month: str | None = Field(None, alias="from")
    to_month: str | None = Field(None, alias="to")
    year: str | None = None

    def to_params(self) -> dict[str, str | None]:
        return {
            "date": self.date,
            "month": self.month,
            "from": self.from_month,
            "to": self.to_month,
            "year": self.year,
        }


class ReportTotalsOut(Schema):
    income: str
    expense: str
    net: str


class ReportRowOut(ReportTotalsOut):
    first: date
    last: date


class ReportCategoryOut(Schema):
    category_id: UUID | None
    name: str
    amount: str
    share: str
    children: list[ReportCategoryOut]

    @classmethod
    def from_line(cls, line: CategoryLine, *, minor_units: int) -> ReportCategoryOut:
        return cls(
            category_id=line.category_id, name=line.name, share=line.share,
            amount=format_amount(line.amount, minor_units=minor_units),
            children=[cls.from_line(child, minor_units=minor_units) for child in line.children],
        )  # fmt: skip


class ReportWalletOut(Schema):
    wallet_id: UUID | None
    name: str
    start: str
    income: str
    expense: str
    transfer_in: str
    transfer_out: str
    end: str

    @classmethod
    def from_line(cls, line: WalletLine, *, minor_units: int) -> ReportWalletOut:
        return cls(
            wallet_id=line.wallet_id, name=line.name,
            start=format_amount(line.start, minor_units=minor_units),
            income=format_amount(line.income, minor_units=minor_units),
            expense=format_amount(line.expense, minor_units=minor_units),
            transfer_in=format_amount(line.transfer_in, minor_units=minor_units),
            transfer_out=format_amount(line.transfer_out, minor_units=minor_units),
            end=format_amount(line.end, minor_units=minor_units),
        )  # fmt: skip


def _formatted_totals(totals: PeriodTotals, *, minor_units: int) -> dict[str, str]:
    return {
        "income": format_amount(totals.income, minor_units=minor_units),
        "expense": format_amount(totals.expense, minor_units=minor_units),
        "net": format_amount(totals.net, minor_units=minor_units),
    }


class ReportCurrencyOut(Schema):
    currency: str
    totals: ReportTotalsOut
    expense: list[ReportCategoryOut]
    income: list[ReportCategoryOut]
    wallets: list[ReportWalletOut]
    wallet_total: ReportWalletOut
    rows: list[ReportRowOut]

    @classmethod
    def from_block(cls, block: CurrencyBlock) -> ReportCurrencyOut:
        units = block.minor_units
        return cls(
            currency=block.code,
            totals=ReportTotalsOut(**_formatted_totals(block.totals, minor_units=units)),
            expense=[
                ReportCategoryOut.from_line(line, minor_units=units) for line in block.expense
            ],
            income=[ReportCategoryOut.from_line(line, minor_units=units) for line in block.income],
            wallets=[ReportWalletOut.from_line(line, minor_units=units) for line in block.wallets],
            wallet_total=ReportWalletOut.from_line(block.wallet_total, minor_units=units),
            rows=[
                ReportRowOut(
                    first=row.first, last=row.last, **_formatted_totals(row, minor_units=units)
                )
                for row in block.rows
            ],
        )


class ReportOut(Schema):
    kind: PeriodKind
    first: date
    last: date
    currencies: list[ReportCurrencyOut]

    @classmethod
    def from_report(cls, report: Report) -> ReportOut:
        return cls(
            kind=report.period.kind,
            first=report.period.first,
            last=report.period.last,
            currencies=[ReportCurrencyOut.from_block(block) for block in report.currencies],
        )


class WalletIn(Schema):
    model_config = ConfigDict(extra="forbid")

    names: list[NameIn] = Field(max_length=20)
    wallet_type: WalletType
    currency: UUID
    opening_balance: str
    opened_on: ApiDate | None = None
    note: str = ""
    mail_tails: str = ""


class WalletPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    wallet_type: WalletType | None = None
    currency: UUID | None = None
    opening_balance: str | None = None
    opened_on: ApiDate | None = None  # The service rejects an explicit null with the date error.
    closed: bool | None = None
    note: str | None = None
    mail_tails: str | None = None


class WalletCurrencyOut(Schema):
    id: UUID
    code: str
    minor_units: int


class WalletOut(EntryOut):
    wallet_type: WalletType
    currency: WalletCurrencyOut
    opening_balance: str
    balance: str
    opened_on: date
    closed: bool
    note: str
    mail_tails: str

    @staticmethod
    def resolve_opening_balance(wallet: Wallet) -> str:
        return format_amount(wallet.opening_balance, minor_units=wallet.currency.minor_units)

    @staticmethod
    def resolve_balance(wallet: Wallet) -> str:
        return format_amount(wallet.balance, minor_units=wallet.currency.minor_units)


class WalletDetailOut(WalletOut):
    names: list[NameOut] = Field(validation_alias="pv_wallet_names")
    tags: list[EntryTagOut] = Field(validation_alias="pv_wallet_tags")
    created_at: datetime
    updated_at: datetime


class CategoryIn(Schema):
    name: str
    flow: CategoryFlow
    parent: UUID | None = None


class CategoryPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    parent: UUID | None = None


class CategoryOut(Schema):
    id: UUID
    name: str
    flow: CategoryFlow
    parent: UUID | None
    seeded: bool

    @staticmethod
    def resolve_parent(category: Category) -> UUID | None:
        return category.parent_id


class LedgerFilters(Schema):
    wallet: UUID | None = None
    flow: LedgerFlow | None = None
    category: UUID | None = None
    date_from: ApiDate | None = Field(None, alias="from")
    date_to: ApiDate | None = Field(None, alias="to")


class LedgerIn(Schema):
    flow: LedgerFlow
    wallet: UUID
    amount: str
    category: UUID | None = None
    to_wallet: UUID | None = None
    to_amount: str | None = None
    occurred_on: ApiDate | None = None
    note: str = ""


class LedgerPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    flow: LedgerFlow | None = None
    wallet: UUID | None = None
    amount: str | None = None
    category: UUID | None = None
    to_wallet: UUID | None = None
    to_amount: str | None = None
    occurred_on: ApiDate | None = None
    note: str | None = None
    not_duplicate: StrictBool | None = None


class LedgerOut(Schema):
    id: UUID
    flow: LedgerFlow
    wallet: UUID
    amount: str
    currency: str
    category: UUID | None
    to_wallet: UUID | None
    to_amount: str | None
    to_currency: str | None
    occurred_on: date
    note: str
    not_duplicate: bool
    source: LedgerSource

    @staticmethod
    def resolve_wallet(entry: LedgerEntry) -> UUID:
        return cast(UUID, entry.wallet_id)

    @staticmethod
    def resolve_amount(entry: LedgerEntry) -> str:
        return format_amount(entry.amount, minor_units=entry.wallet.currency.minor_units)

    @staticmethod
    def resolve_currency(entry: LedgerEntry) -> str:
        return entry.wallet.currency.code

    @staticmethod
    def resolve_category(entry: LedgerEntry) -> UUID | None:
        return entry.category_id

    @staticmethod
    def resolve_to_wallet(entry: LedgerEntry) -> UUID | None:
        return entry.to_wallet_id

    @staticmethod
    def resolve_to_amount(entry: LedgerEntry) -> str | None:
        if entry.to_wallet is None or entry.to_amount is None:
            return None
        return format_amount(entry.to_amount, minor_units=entry.to_wallet.currency.minor_units)

    @staticmethod
    def resolve_to_currency(entry: LedgerEntry) -> str | None:
        return entry.to_wallet.currency.code if entry.to_wallet is not None else None


class DuplicateGroupOut(Schema):
    entries: list[LedgerOut]


class NotDuplicatesIn(Schema):
    model_config = ConfigDict(extra="forbid")

    entries: list[UUID] = Field(min_length=1, max_length=1000)


class WalletCheckIn(Schema):
    model_config = ConfigDict(extra="forbid")

    balance: str
    checked_on: ApiDate | None = None


def _check_fields(result: CheckResult) -> dict[str, object]:
    units = result.check.wallet.currency.minor_units
    return {
        "id": result.check.pk,
        "checked_on": result.check.checked_on,
        "balance": format_amount(result.check.balance, minor_units=units),
        "state": result.state,
        "ledger_balance": (
            None
            if result.ledger_balance is None
            else format_amount(result.ledger_balance, minor_units=units)
        ),
        "difference": (
            None
            if result.difference is None
            else format_amount(result.difference, minor_units=units)
        ),
    }


class WalletCheckOut(Schema):
    id: UUID
    checked_on: date
    balance: str
    state: CheckState
    ledger_balance: str | None
    difference: str | None

    @classmethod
    def from_result(cls, result: CheckResult) -> WalletCheckOut:
        return cls.model_validate(_check_fields(result))


class WalletCheckSinceOut(Schema):
    id: UUID
    checked_on: date


class WalletCheckHintOut(Schema):
    entry: LedgerOut
    reason: HintReason


class WalletCheckDetailOut(WalletCheckOut):
    since: WalletCheckSinceOut | None
    entries: list[LedgerOut]
    entry_count: int
    hints: list[WalletCheckHintOut]


def check_detail_payload(detail: CheckDetail) -> dict[str, object]:
    """Raw payload for `WalletCheckDetailOut`, keeping ORM entries for ninja's single pass."""
    return {
        **_check_fields(detail.result),
        "since": (
            None
            if detail.since is None
            else {"id": detail.since.pk, "checked_on": detail.since.checked_on}
        ),
        "entries": detail.entries,
        "entry_count": detail.entry_count,
        "hints": detail.hints,
    }


class BudgetFilters(Schema):
    month: str | None = None
    currency: UUID | None = None


class BudgetItemIn(Schema):
    model_config = ConfigDict(extra="forbid")

    category: UUID
    amount: str | None


class BudgetsPutIn(Schema):
    model_config = ConfigDict(extra="forbid")

    month: ApiDate
    currency: UUID
    only_this_month: StrictBool = False
    budgets: list[BudgetItemIn]

    @field_validator("budgets")
    @classmethod
    def _unique_categories(cls, value: list[BudgetItemIn]) -> list[BudgetItemIn]:
        seen: set[UUID] = set()
        for item in value:
            if item.category in seen:
                raise ValueError("Duplicate category in budgets payload.")
            seen.add(item.category)
        return value


class BudgetLineOut(Schema):
    category_id: UUID
    name: str
    parent_id: UUID | None
    amount: str | None
    only_this_month: bool
    spent: str
    left: str | None
    state: BudgetState | None
    spent_before: str

    @classmethod
    def from_line(cls, line: BudgetLine, *, minor_units: int) -> BudgetLineOut:
        return cls(
            category_id=line.category_id,
            name=line.name,
            parent_id=line.parent_id,
            amount=(
                None if line.amount is None else format_amount(line.amount, minor_units=minor_units)
            ),
            only_this_month=line.only_this_month,
            spent=format_amount(line.spent, minor_units=minor_units),
            left=None if line.left is None else format_amount(line.left, minor_units=minor_units),
            state=line.state,
            spent_before=format_amount(line.spent_before, minor_units=minor_units),
        )


class BudgetTotalOut(Schema):
    amount: str | None
    spent: str
    left: str | None
    state: BudgetState | None
    spent_before: str

    @classmethod
    def from_total(cls, total: BudgetTotal, *, minor_units: int) -> BudgetTotalOut:
        return cls(
            amount=(
                None
                if total.amount is None
                else format_amount(total.amount, minor_units=minor_units)
            ),
            spent=format_amount(total.spent, minor_units=minor_units),
            left=(
                None if total.left is None else format_amount(total.left, minor_units=minor_units)
            ),
            state=total.state,
            spent_before=format_amount(total.spent_before, minor_units=minor_units),
        )


class BudgetPageOut(Schema):
    month: date
    currency: WalletCurrencyOut
    editable: bool
    budgets: list[BudgetLineOut]
    total: BudgetTotalOut

    @classmethod
    def from_page(cls, page: BudgetPage, *, editable: bool) -> BudgetPageOut:
        units = page.currency.minor_units
        return cls(
            month=page.month,
            currency=WalletCurrencyOut(
                id=page.currency.id, code=page.currency.code, minor_units=units
            ),
            editable=editable,
            budgets=[BudgetLineOut.from_line(line, minor_units=units) for line in page.lines],
            total=BudgetTotalOut.from_total(page.total, minor_units=units),
        )


class RecurringIn(Schema):
    model_config = ConfigDict(extra="forbid")

    name: str
    flow: LedgerFlow
    wallet: UUID
    amount: str | None = None
    category: UUID | None = None
    to_wallet: UUID | None = None
    unit: RepeatUnit = RepeatUnit.MONTH
    every: StrictInt = 1
    first_on: ApiDate
    last_on: ApiDate | None = None


class RecurringPatch(Schema):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    flow: LedgerFlow | None = None
    wallet: UUID | None = None
    amount: str | None = None
    category: UUID | None = None
    to_wallet: UUID | None = None
    unit: RepeatUnit | None = None
    every: StrictInt | None = None
    first_on: ApiDate | None = None
    last_on: ApiDate | None = None


class RecurringTurnOut(Schema):
    due_on: date
    decision: TurnState
    entry: UUID | None
    state: str

    @classmethod
    def from_row(cls, row: TurnHistoryRow) -> RecurringTurnOut:
        return cls(
            due_on=row.due_on,
            decision=row.state,
            entry=row.entry.pk if row.entry is not None else None,
            state=row.state_token,
        )


class RecurringOut(Schema):
    id: UUID
    name: str
    flow: LedgerFlow
    wallet: UUID
    amount: str | None
    currency: str
    category: UUID | None
    to_wallet: UUID | None
    unit: RepeatUnit
    every: int
    first_on: date
    last_on: date | None
    remind_from: date
    next_due: date | None

    @classmethod
    def from_repeat(cls, repeat: Recurring, *, next_due: date | None) -> RecurringOut:
        currency = repeat.wallet.currency
        return cls(
            id=repeat.pk,
            name=repeat.name,
            flow=LedgerFlow(repeat.flow),
            wallet=repeat.wallet_id,
            amount=(
                None
                if repeat.amount is None
                else format_amount(repeat.amount, minor_units=currency.minor_units)
            ),
            currency=currency.code,
            category=repeat.category_id,
            to_wallet=repeat.to_wallet_id,
            unit=RepeatUnit(repeat.unit),
            every=repeat.every,
            first_on=repeat.first_on,
            last_on=repeat.last_on,
            remind_from=repeat.remind_from,
            next_due=next_due,
        )


class RecurringDetailOut(RecurringOut):
    turns: list[RecurringTurnOut]

    @classmethod
    def from_detail(
        cls,
        repeat: Recurring,
        *,
        next_due: date | None,
        turns: list[TurnHistoryRow],
    ) -> RecurringDetailOut:
        base = RecurringOut.from_repeat(repeat, next_due=next_due)
        return cls(
            **base.model_dump(),
            turns=[RecurringTurnOut.from_row(item) for item in turns],
        )


class ReviewRepeatOut(Schema):
    recurring_id: UUID
    due_on: date
    name: str
    flow: LedgerFlow
    wallet: UUID
    to_wallet: UUID | None
    category: UUID | None
    amount: str | None
    look_alike: LedgerOut | None
    state: str


def review_row_payload(row: ReviewRow) -> dict[str, object]:
    """Raw payload for `ReviewRepeatOut`, keeping ORM `look_alike` for ninja's single pass."""
    repeat = row.recurring
    units = repeat.wallet.currency.minor_units
    return {
        "recurring_id": repeat.pk,
        "due_on": row.due_on,
        "name": repeat.name,
        "flow": LedgerFlow(repeat.flow),
        "wallet": repeat.wallet_id,
        "to_wallet": repeat.to_wallet_id,
        "category": repeat.category_id,
        "amount": (
            None if repeat.amount is None else format_amount(repeat.amount, minor_units=units)
        ),
        "look_alike": row.look_alike,
        "state": row.state,
    }


class ComingRepeatOut(Schema):
    recurring_id: UUID
    due_on: date
    name: str
    flow: LedgerFlow
    wallet: UUID
    to_wallet: UUID | None
    category: UUID | None
    amount: str | None

    @classmethod
    def from_row(cls, row: ComingRow) -> ComingRepeatOut:
        repeat = row.recurring
        units = repeat.wallet.currency.minor_units
        return cls(
            recurring_id=repeat.pk,
            due_on=row.due_on,
            name=repeat.name,
            flow=LedgerFlow(repeat.flow),
            wallet=repeat.wallet_id,
            to_wallet=repeat.to_wallet_id,
            category=repeat.category_id,
            amount=(
                None if repeat.amount is None else format_amount(repeat.amount, minor_units=units)
            ),
        )


class ReviewOut(Schema):
    repeats: list[ReviewRepeatOut]
    total: int
    coming: list[ComingRepeatOut]


class TurnAction(StrEnum):
    RECORD = "record"
    SKIP = "skip"
    TAKE = "take"
    REOPEN = "reopen"


class TurnActionIn(Schema):
    model_config = ConfigDict(extra="forbid")

    action: TurnAction
    state: str
    amount: str | None = None
    entry: UUID | None = None

    @model_validator(mode="after")
    def _check_action_fields(self) -> TurnActionIn:
        if self.action is not TurnAction.RECORD and self.amount is not None:
            raise ValueError("amount is only allowed for action='record'.")
        if self.action is not TurnAction.TAKE and self.entry is not None:
            raise ValueError("entry is only allowed for action='take'.")
        if self.action is TurnAction.TAKE and self.entry is None:
            raise ValueError("entry is required for action='take'.")
        return self


class TurnActionOut(Schema):
    recurring_id: UUID
    due_on: date
    decision: TurnState
    entry: LedgerOut | None
    state: str


class UnknownTailOut(Schema):
    tail: str
    kind: BankMailKind


class WaitingMailOut(Schema):
    id: UUID
    kind: BankMailKind
    message_id: str
    day: date
    payee: str
    note: str
    amount_text: str
    currency: str
    wallet: UUID | None
    wallets: list[UUID]
    amount: str | None
    is_foreign: bool
    flow: LedgerFlow | None
    category: UUID | None
    to_wallet: UUID | None
    remember: bool
    problem: MailProblem
    reason: WaitingReason | None
    reason_text: str
    announced_before: date | None
    state: str

    @classmethod
    def from_row(cls, row: WaitingMailRow) -> WaitingMailOut:
        mail = row.mail
        formatted_amount = (
            format_amount(row.amount, minor_units=row.wallet.currency.minor_units)
            if row.wallet is not None and row.amount is not None
            else None
        )
        return cls(
            id=mail.pk,
            kind=BankMailKind(mail.kind),
            message_id=mail.message_id,
            day=row.day,
            payee=row.payee_display,
            note=row.note,
            amount_text=mail.amount_text,
            currency=mail.currency_code,
            wallet=row.wallet.pk if row.wallet is not None else None,
            wallets=[w.pk for w in row.wallets],
            amount=formatted_amount,
            is_foreign=row.is_foreign,
            flow=row.target.flow if row.target is not None else None,
            category=row.target.category_id if row.target is not None else None,
            to_wallet=row.target.to_wallet_id if row.target is not None else None,
            remember=row.remember,
            problem=MailProblem(mail.problem),
            reason=row.reason,
            reason_text=displays.waiting_reason_text(row),
            announced_before=row.announced_before,
            state=row.state,
        )


class SkippedMailOut(Schema):
    id: UUID
    kind: BankMailKind
    message_id: str
    day: date
    payee: str
    note: str
    amount_text: str
    currency: str
    problem: MailProblem
    state: str

    @classmethod
    def from_row(cls, row: SkippedMailRow) -> SkippedMailOut:
        mail = row.mail
        return cls(
            id=mail.pk,
            kind=BankMailKind(mail.kind),
            message_id=mail.message_id,
            day=row.day,
            payee=row.payee_display,
            note=row.note,
            amount_text=mail.amount_text,
            currency=mail.currency_code,
            problem=MailProblem(mail.problem),
            state=row.state,
        )


class OtherMailOut(Schema):
    id: UUID
    kind: BankMailKind
    message_id: str
    day: date
    subject: str

    @classmethod
    def from_row(cls, row: OtherMailRow) -> OtherMailOut:
        mail = row.mail
        return cls(
            id=mail.pk,
            kind=BankMailKind(mail.kind),
            message_id=mail.message_id,
            day=row.day,
            subject=row.subject,
        )


class BankMailConnectionOut(Schema):
    connected: bool
    reading_from: date | None
    last_ok_at: datetime | None
    problem: str

    @classmethod
    def from_state(cls, state: ConnectionState) -> BankMailConnectionOut:
        return cls(
            connected=state.connected,
            reading_from=state.read_from,
            last_ok_at=state.last_ok_at,
            problem=state.page_message,
        )


class BankMailReadOut(Schema):
    entered: int
    waiting: int
    more: bool


class BankMailListOut(Schema):
    connection: BankMailConnectionOut
    waiting: list[WaitingMailOut]
    waiting_total: int
    unknown_tails: list[UnknownTailOut]
    skipped: list[SkippedMailOut]
    skipped_total: int
    other: list[OtherMailOut]


class BankMailAction(StrEnum):
    RECORD = "record"
    SKIP = "skip"
    REOPEN = "reopen"


class BankMailActionIn(Schema):
    model_config = ConfigDict(extra="forbid")

    action: BankMailAction
    state: str
    flow: LedgerFlow | None = None
    wallet: UUID | None = None
    category: UUID | None = None
    to_wallet: UUID | None = None
    to_amount: str | None = None
    amount: str | None = None
    occurred_on: ApiDate | None = None
    note: str | None = None
    remember: StrictBool = False

    @model_validator(mode="after")
    def _check_action_fields(self) -> BankMailActionIn:
        if self.action is BankMailAction.RECORD:
            if self.flow is None:
                raise ValueError("flow is required for action='record'.")
            return self
        record_only = (
            self.flow,
            self.wallet,
            self.category,
            self.to_wallet,
            self.to_amount,
            self.amount,
            self.occurred_on,
            self.note,
        )
        if any(value is not None for value in record_only) or self.remember:
            raise ValueError("Transaction fields are only allowed for action='record'.")
        return self


class BankMailActionOut(Schema):
    id: UUID
    mail_state: MailState
    entry: LedgerOut | None
    state: str
