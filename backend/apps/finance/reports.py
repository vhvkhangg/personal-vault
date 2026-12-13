"""Read-only reports over the finance visibility selectors."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from math import floor
from uuid import UUID

from django.db import transaction
from django.db.models import DateField, Q, QuerySet, Sum
from django.db.models.functions import TruncMonth

from apps.finance import selectors
from apps.finance.models import FIRST_OPENED_ON, LAST_OPENED_ON, Category, LedgerEntry, LedgerFlow
from apps.vault.selectors import PRIMARY_NAME, VaultError
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

FIRST_REPORT_MONTH = FIRST_OPENED_ON
LAST_REPORT_MONTH = LAST_OPENED_ON.replace(day=1)
_MONTH_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}")


class InvalidReportMonth(VaultError):
    public_message = "Chọn một tháng từ 01/1900 đến tháng này."

    def __init__(self) -> None:
        super().__init__(self.public_message)


@dataclass(frozen=True, slots=True)
class MonthTotals:
    month: date
    income: int
    expense: int
    net: int


@dataclass(frozen=True, slots=True)
class CategoryLine:
    category_id: UUID | None
    name: str
    amount: int
    share: str
    children: tuple[CategoryLine, ...]


@dataclass(frozen=True, slots=True)
class WalletLine:
    wallet_id: UUID | None
    name: str
    start: int
    income: int
    expense: int
    transfer_in: int
    transfer_out: int
    end: int


@dataclass(frozen=True, slots=True)
class CurrencyBlock:
    code: str
    minor_units: int
    totals: MonthTotals
    expense: tuple[CategoryLine, ...]
    income: tuple[CategoryLine, ...]
    wallets: tuple[WalletLine, ...]
    wallet_total: WalletLine
    months: tuple[MonthTotals, ...]


@dataclass(frozen=True, slots=True)
class MonthlyReport:
    month: date | None
    currencies: tuple[CurrencyBlock, ...]

    @property
    def has_entries(self) -> bool:
        return any(
            block.totals.income
            or block.totals.expense
            or block.wallet_total.transfer_in
            or block.wallet_total.transfer_out
            for block in self.currencies
        )


def parse_report_month(text: str | None, *, today: date) -> date:
    current = today.replace(day=1)
    if not text:
        month = current
    else:
        if _MONTH_TEXT.fullmatch(text) is None:
            raise InvalidReportMonth
        try:
            month = date.fromisoformat(f"{text}-01")
        except ValueError:
            raise InvalidReportMonth from None
    if not FIRST_REPORT_MONTH <= month <= min(current, LAST_REPORT_MONTH):
        raise InvalidReportMonth
    return month


def share_text(part: int, whole: int) -> str:
    if not whole:
        return "0%"
    share = Fraction(part * 100, whole)
    half = Fraction(1, 2)
    return "< 1%" if 0 < share < half else f"{floor(share + half)}%"


def monthly_report(*, mode: PrivacyMode, month: date) -> MonthlyReport:
    if mode is not PrivacyMode.PRIVATE:
        return MonthlyReport(None, ())

    months = tuple(_offset_month(month, -offset) for offset in range(12))
    end = _offset_month(month, 1)
    # Sync may update the ledger while the owner opens the report.
    with transaction.atomic(savepoint=False):
        ledger = selectors.ledger_rows(mode=mode).filter(occurred_on__lt=end)
        entries = ledger.filter(flow__in=(LedgerFlow.INCOME, LedgerFlow.EXPENSE))
        history = _history_sums(entries, start=months[-1])
        monthly_categories = _category_sums(entries, start=month)
        wallets = _wallet_lines(ledger, mode=mode, month=month, end=end)
        categories = {row.pk: row for row in selectors.category_rows(mode=mode)}

    blocks = []
    for (code, minor_units), lines in sorted(
        wallets.items(), key=lambda item: _currency_order(item[0])
    ):
        totals = tuple(_totals(day, history.get(code, {})) for day in months)
        selected = totals[0]
        by_flow = monthly_categories.get(code, {})
        blocks.append(CurrencyBlock(
            code=code, minor_units=minor_units, totals=selected,
            expense=_category_lines(
                by_flow.get(LedgerFlow.EXPENSE, {}), categories, selected.expense
            ),
            income=_category_lines(by_flow.get(LedgerFlow.INCOME, {}), categories, selected.income),
            wallets=tuple(lines), wallet_total=_wallet_total(lines), months=totals,
        ))  # fmt: skip
    return MonthlyReport(month, tuple(blocks))


def _currency_order(currency: tuple[str, int]) -> tuple[bool, str]:
    code, _ = currency
    return code != "VND", code


def _offset_month(month: date, offset: int) -> date:
    year, index = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, index + 1, 1)


def _history_sums(
    entries: QuerySet[LedgerEntry], *, start: date
) -> dict[str, dict[tuple[date, str], int]]:
    rows = (
        entries.filter(occurred_on__gte=start)
        .annotate(report_month=TruncMonth("occurred_on", output_field=DateField()))
        .order_by()
        .values("wallet__currency__code", "report_month", "flow")
        .annotate(total=Sum("amount"))
        .values_list("wallet__currency__code", "report_month", "flow", "total")
    )
    sums: dict[str, dict[tuple[date, str], int]] = defaultdict(dict)
    for code, month, flow, amount in rows:
        sums[code][month, flow] = amount
    return sums


def _totals(month: date, amounts: dict[tuple[date, str], int]) -> MonthTotals:
    income = amounts.get((month, LedgerFlow.INCOME), 0)
    expense = amounts.get((month, LedgerFlow.EXPENSE), 0)
    return MonthTotals(month, income, expense, income - expense)


def _category_sums(
    entries: QuerySet[LedgerEntry], *, start: date
) -> dict[str, dict[str, dict[UUID, int]]]:
    rows = (
        entries.filter(occurred_on__gte=start)
        .order_by()
        .values("wallet__currency__code", "flow", "category_id")
        .annotate(total=Sum("amount"))
        .values_list("wallet__currency__code", "flow", "category_id", "total")
    )
    sums: dict[str, dict[str, dict[UUID, int]]] = defaultdict(lambda: defaultdict(dict))
    for code, flow, category_id, amount in rows:
        if category_id is not None:
            sums[code][flow][category_id] = amount
    return sums


def _category_order(line: CategoryLine) -> tuple[int, tuple[object, ...]]:
    return -line.amount, vietnamese_sort_key(line.name)


def _category_lines(
    amounts: dict[UUID, int], categories: dict[UUID, Category], whole: int
) -> tuple[CategoryLine, ...]:
    children: dict[UUID, list[CategoryLine]] = defaultdict(list)
    roots: set[UUID] = set()
    for pk, amount in amounts.items():
        category = categories[pk]
        if category.parent_id is None:
            roots.add(pk)
        else:
            roots.add(category.parent_id)
            children[category.parent_id].append(
                CategoryLine(pk, category.name, amount, share_text(amount, whole), ())
            )

    lines = []
    for pk in roots:
        own = amounts.get(pk, 0)
        breakdown = children[pk]
        amount = own + sum(line.amount for line in breakdown)
        if own and breakdown:
            breakdown.append(CategoryLine(None, "Chung", own, share_text(own, whole), ()))
        lines.append(CategoryLine(
            pk, categories[pk].name, amount, share_text(amount, whole),
            tuple(sorted(breakdown, key=_category_order)),
        ))  # fmt: skip
    return tuple(sorted(lines, key=_category_order))


_WALLET_FLOWS = (
    ("income", LedgerFlow.INCOME, "wallet", "amount"),
    ("expense", LedgerFlow.EXPENSE, "wallet", "amount"),
    ("transfer_in", LedgerFlow.TRANSFER, "to_wallet", "to_amount"),
    ("transfer_out", LedgerFlow.TRANSFER, "wallet", "amount"),
)


def _wallet_lines(
    ledger: QuerySet[LedgerEntry], *, mode: PrivacyMode, month: date, end: date
) -> dict[tuple[str, int], list[WalletLine]]:
    sums = {
        f"report_{period}_{name}": selectors._ledger_sum(
            ledger,
            flow,
            wallet_field=side,
            amount_field=amount,
            period=condition,
        )
        for period, condition in (
            ("prior", Q(occurred_on__lt=month)),
            ("current", Q(occurred_on__gte=month)),
        )
        for name, flow, side, amount in _WALLET_FLOWS
    }
    rows = (
        selectors.wallet_rows(mode=mode)
        .filter(opened_on__lt=end)
        .annotate(**sums)
        .order_by("pk")
        .values_list(
            "pk", PRIMARY_NAME, "wallet_type", "closed", "currency__code", "currency__minor_units",
            "opening_balance", *sums,
        )
    )  # fmt: skip
    ordered = sorted(
        rows, key=lambda row: selectors._wallet_sort_key(row[2], closed=row[3], name=row[1] or "")
    )
    by_currency: dict[tuple[str, int], list[WalletLine]] = defaultdict(list)
    for (
        pk, name, _, closed, code, minor_units, opening, prior_in, prior_out, prior_transfer_in,
        prior_transfer_out, income, expense, transfer_in, transfer_out,
    ) in ordered:  # fmt: skip
        start = opening + prior_in - prior_out + prior_transfer_in - prior_transfer_out
        finish = start + income - expense + transfer_in - transfer_out
        if closed and not any((finish, income, expense, transfer_in, transfer_out)):
            continue
        by_currency[code, minor_units].append(
            WalletLine(pk, name or "", start, income, expense, transfer_in, transfer_out, finish)
        )
    return by_currency


def _wallet_total(lines: list[WalletLine]) -> WalletLine:
    return WalletLine(
        wallet_id=None, name="Tổng", start=sum(line.start for line in lines),
        income=sum(line.income for line in lines), expense=sum(line.expense for line in lines),
        transfer_in=sum(line.transfer_in for line in lines),
        transfer_out=sum(line.transfer_out for line in lines), end=sum(line.end for line in lines),
    )  # fmt: skip
