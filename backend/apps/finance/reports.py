"""Read-only reports over the finance visibility selectors."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from math import floor
from uuid import UUID

from django.db import transaction
from django.db.models import DateField, Q, QuerySet, Sum
from django.db.models.functions import TruncMonth, TruncWeek

from apps.finance import budgets, selectors
from apps.finance.budgets import BudgetState
from apps.finance.models import DEFAULT_CURRENCY_CODE, Category, LedgerEntry, LedgerFlow
from apps.finance.periods import Period, PeriodKind
from apps.vault.selectors import PRIMARY_NAME
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key


@dataclass(frozen=True, slots=True)
class PeriodTotals:
    first: date
    last: date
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
    budget: int | None = None
    budget_left: int | None = None
    budget_state: BudgetState | None = None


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
    totals: PeriodTotals
    expense: tuple[CategoryLine, ...]
    income: tuple[CategoryLine, ...]
    wallets: tuple[WalletLine, ...]
    wallet_total: WalletLine
    rows: tuple[PeriodTotals, ...]


@dataclass(frozen=True, slots=True)
class Report:
    period: Period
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


def share_text(part: int, whole: int) -> str:
    if not whole:
        return "0%"
    share = Fraction(part * 100, whole)
    half = Fraction(1, 2)
    return "< 1%" if 0 < share < half else f"{floor(share + half)}%"


def _build_report(
    *,
    mode: PrivacyMode,
    period: Period,
    today: date,
    expense_budgets: dict[str, dict[UUID, int]],
) -> Report:
    table_rows = period.rows(today=today)
    ledger = selectors.ledger_rows(mode=mode).filter(occurred_on__lte=period.last)
    entries = ledger.filter(flow__in=(LedgerFlow.INCOME, LedgerFlow.EXPENSE))
    period_sums, period_currencies = _period_sums(entries, start=period.first)
    row_sums, row_currencies = _row_sums(entries, kind=period.kind, table_rows=table_rows)
    period_categories = _category_sums(entries, start=period.first)
    wallets = _wallet_lines(ledger, mode=mode, period=period)
    categories = {row.pk: row for row in selectors.category_rows()}

    currencies = set(wallets) | row_currencies | period_currencies
    blocks = []
    for code, minor_units in sorted(currencies, key=_currency_order):
        selected = _totals(period.first, period.last, period_sums.get(code, {}))
        rows = tuple(_row_totals(row, row_sums.get(code, {})) for row in table_rows)
        lines = wallets.get((code, minor_units), [])
        by_flow = period_categories.get(code, {})
        blocks.append(CurrencyBlock(
            code=code, minor_units=minor_units, totals=selected,
            expense=_category_lines(
                by_flow.get(LedgerFlow.EXPENSE, {}),
                categories,
                selected.expense,
                category_budgets=expense_budgets.get(code, {}),
            ),
            income=_category_lines(by_flow.get(LedgerFlow.INCOME, {}), categories, selected.income),
            wallets=tuple(lines), wallet_total=_wallet_total(lines), rows=rows,
        ))  # fmt: skip
    return Report(period, tuple(blocks))


def report(*, mode: PrivacyMode, period: Period, today: date) -> Report:
    # Sync may update the ledger while the owner opens the report.
    with transaction.atomic(savepoint=False):
        return _build_report(mode=mode, period=period, today=today, expense_budgets={})


def report_with_budgets(*, mode: PrivacyMode, period: Period, today: date) -> Report:
    """The report plus monthly expense budgets for the admin HTML page, in one transaction."""
    with transaction.atomic(savepoint=False):
        expense_budgets = (
            budgets.month_expense_budgets(mode=mode, month=period.first)
            if period.kind is PeriodKind.MONTH
            else {}
        )
        return _build_report(mode=mode, period=period, today=today, expense_budgets=expense_budgets)


def _currency_order(currency: tuple[str, int]) -> tuple[bool, str]:
    code, _ = currency
    return code != DEFAULT_CURRENCY_CODE, code


def _period_sums(
    entries: QuerySet[LedgerEntry], *, start: date
) -> tuple[dict[str, dict[str, int]], set[tuple[str, int]]]:
    rows = (
        entries.filter(occurred_on__gte=start)
        .order_by()
        .values("wallet__currency__code", "wallet__currency__minor_units", "flow")
        .annotate(total=Sum("amount"))
        .values_list("wallet__currency__code", "wallet__currency__minor_units", "flow", "total")
    )
    sums: dict[str, dict[str, int]] = defaultdict(dict)
    currencies: set[tuple[str, int]] = set()
    for code, minor_units, flow, amount in rows:
        sums[code][flow] = amount
        currencies.add((code, minor_units))
    return sums, currencies


def _row_sums(
    entries: QuerySet[LedgerEntry], *, kind: PeriodKind, table_rows: tuple[Period, ...]
) -> tuple[dict[str, dict[tuple[date, str], int]], set[tuple[str, int]]]:
    trunc = (
        TruncWeek("occurred_on", output_field=DateField())
        if kind is PeriodKind.WEEK
        else TruncMonth("occurred_on", output_field=DateField())
    )
    rows = (
        entries.filter(occurred_on__range=(table_rows[-1].first, table_rows[0].last))
        .annotate(report_bucket=trunc)
        .order_by()
        .values("wallet__currency__code", "wallet__currency__minor_units", "report_bucket", "flow")
        .annotate(total=Sum("amount"))
        .values_list(
            "wallet__currency__code",
            "wallet__currency__minor_units",
            "report_bucket",
            "flow",
            "total",
        )
    )
    sums: dict[str, dict[tuple[date, str], int]] = defaultdict(dict)
    currencies: set[tuple[str, int]] = set()
    for code, minor_units, bucket, flow, amount in rows:
        sums[code][bucket, flow] = amount
        currencies.add((code, minor_units))
    return sums, currencies


def _totals(first: date, last: date, amounts: dict[str, int]) -> PeriodTotals:
    income = amounts.get(LedgerFlow.INCOME, 0)
    expense = amounts.get(LedgerFlow.EXPENSE, 0)
    return PeriodTotals(first, last, income, expense, income - expense)


def _row_totals(row: Period, amounts: dict[tuple[date, str], int]) -> PeriodTotals:
    income = amounts.get((row.first, LedgerFlow.INCOME), 0)
    expense = amounts.get((row.first, LedgerFlow.EXPENSE), 0)
    return PeriodTotals(row.first, row.last, income, expense, income - expense)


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


def _category_line_with_budget(
    category_id: UUID | None,
    name: str,
    amount: int,
    whole: int,
    children: tuple[CategoryLine, ...],
    category_budgets: dict[UUID, int],
) -> CategoryLine:
    budget = category_budgets.get(category_id) if category_id is not None else None
    left = None if budget is None else budget - amount
    state = budgets.budget_state(amount, budget)
    return CategoryLine(
        category_id, name, amount, share_text(amount, whole), children, budget, left, state
    )


def _category_lines(
    amounts: dict[UUID, int],
    categories: dict[UUID, Category],
    whole: int,
    *,
    category_budgets: dict[UUID, int] | None = None,
) -> tuple[CategoryLine, ...]:
    budget_map = category_budgets or {}
    children: dict[UUID, list[CategoryLine]] = defaultdict(list)
    roots: set[UUID] = set()
    for pk, amount in amounts.items():
        category = categories[pk]
        if category.parent_id is None:
            roots.add(pk)
        else:
            roots.add(category.parent_id)
            children[category.parent_id].append(
                _category_line_with_budget(pk, category.name, amount, whole, (), budget_map)
            )

    lines = []
    for pk in roots:
        own = amounts.get(pk, 0)
        breakdown = children[pk]
        amount = own + sum(line.amount for line in breakdown)
        if own and breakdown:
            breakdown.append(CategoryLine(None, "Chung", own, share_text(own, whole), ()))
        lines.append(
            _category_line_with_budget(
                pk,
                categories[pk].name,
                amount,
                whole,
                tuple(sorted(breakdown, key=_category_order)),
                budget_map,
            )
        )
    return tuple(sorted(lines, key=_category_order))


_WALLET_FLOWS = (
    ("income", LedgerFlow.INCOME, "wallet", "amount"),
    ("expense", LedgerFlow.EXPENSE, "wallet", "amount"),
    ("transfer_in", LedgerFlow.TRANSFER, "to_wallet", "to_amount"),
    ("transfer_out", LedgerFlow.TRANSFER, "wallet", "amount"),
)


def _wallet_lines(
    ledger: QuerySet[LedgerEntry], *, mode: PrivacyMode, period: Period
) -> dict[tuple[str, int], list[WalletLine]]:
    sums = {
        f"report_{span}_{name}": selectors.ledger_sum(
            ledger,
            flow,
            wallet_field=side,
            amount_field=amount,
            period=condition,
        )
        for span, condition in (
            ("prior", Q(occurred_on__lt=period.first)),
            ("current", Q(occurred_on__gte=period.first)),
        )
        for name, flow, side, amount in _WALLET_FLOWS
    }
    rows = (
        selectors.wallet_rows(mode=mode)
        .filter(opened_on__lte=period.last)
        .annotate(**sums)
        .order_by("pk")
        .values_list(
            "pk", PRIMARY_NAME, "wallet_type", "closed", "currency__code", "currency__minor_units",
            "opening_balance", *sums,
        )
    )  # fmt: skip
    ordered = sorted(
        rows, key=lambda row: selectors.wallet_sort_key(row[2], closed=row[3], name=row[1] or "")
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
