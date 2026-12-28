"""Read-only monthly budget rules and queries over the finance visibility selectors."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from django.db import transaction
from django.db.models import Q, Sum

from apps.finance import selectors
from apps.finance.displays import category_path
from apps.finance.models import (
    DEFAULT_CURRENCY_CODE,
    FIRST_BUDGET_MONTH,
    LAST_BUDGET_MONTH,
    LAST_OPENED_ON,
    Category,
    CategoryFlow,
    LedgerFlow,
)
from apps.finance.periods import month_last, offset_month
from apps.vault import selectors as vault
from shared.ids import next_rev
from shared.money import display_amount
from shared.privacy import PrivacyMode

MAX_MONTHS_AHEAD = 12
MAX_HOME_PASSED = 5

_MONTH_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}")
_DATE_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class InvalidBudgetMonth(vault.VaultError):
    public_message = "Ngân sách chỉ đặt được cho tháng này và 12 tháng tới."


class BudgetState(StrEnum):
    OK = "ok"
    LOW = "low"
    USED_UP = "used_up"
    OVER = "over"


class BudgetRow(Protocol):
    month: date
    amount: int | None
    month_amount: int | None


@dataclass(frozen=True, slots=True)
class BudgetCurrency:
    id: UUID
    code: str
    minor_units: int


@dataclass(frozen=True, slots=True)
class BudgetLine:
    category_id: UUID
    name: str
    parent_id: UUID | None
    amount: int | None
    only_this_month: bool
    spent: int
    left: int | None
    state: BudgetState | None
    spent_before: int


@dataclass(frozen=True, slots=True)
class BudgetTotal:
    amount: int | None
    spent: int
    left: int | None
    state: BudgetState | None
    spent_before: int


@dataclass(frozen=True, slots=True)
class BudgetPage:
    month: date
    currency: BudgetCurrency
    lines: tuple[BudgetLine, ...]
    total: BudgetTotal


@dataclass(frozen=True, slots=True)
class BudgetNotice:
    text: str
    is_over: bool


@dataclass(frozen=True, slots=True)
class PassedBudgets:
    names: tuple[str, ...]
    first_currency_id: UUID | None


def budget_record_id(category_id: UUID, currency_id: UUID, month: date) -> UUID:
    return next_rev(category_id, f"budget:{currency_id}:{month}")


def budget_rev(base: UUID, *, amount: int | None, month_amount: int | None) -> UUID:
    return next_rev(base, f"{amount}:{month_amount}")


def editable_month_bounds(*, today: date) -> tuple[date, date]:
    current = min(today, LAST_OPENED_ON).replace(day=1)
    return current, min(offset_month(current, MAX_MONTHS_AHEAD), LAST_BUDGET_MONTH)


def is_editable_month(month: date, *, today: date) -> bool:
    first, last = editable_month_bounds(today=today)
    return month.day == 1 and first <= month <= last


def parse_month_day(text: str) -> date | None:
    """Parse an exact `YYYY-MM-01` first day in 01/1900-12/2100, else None."""
    if _DATE_TEXT.fullmatch(text) is None:
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None
    if parsed.day != 1 or not FIRST_BUDGET_MONTH <= parsed <= LAST_BUDGET_MONTH:
        return None
    return parsed


def parse_budget_month(text: str | None, *, today: date) -> date:
    current, latest = editable_month_bounds(today=today)
    if text is None or text == "":
        return current
    raw = f"{text}-01" if _MONTH_TEXT.fullmatch(text) is not None else text
    parsed = parse_month_day(raw)
    if parsed is None or parsed > latest:
        raise InvalidBudgetMonth
    return parsed


def budget_for(rows: Iterable[BudgetRow], month: date) -> tuple[int | None, bool]:
    """Effective budget for `month` and whether it comes from `month_amount`."""
    latest_month: date | None = None
    latest_amount: int | None = None
    for row in rows:
        if row.month == month and row.month_amount is not None:
            return (None if row.month_amount == 0 else row.month_amount), True
        if (
            row.month <= month
            and row.amount is not None
            and (latest_month is None or row.month > latest_month)
        ):
            latest_month = row.month
            latest_amount = row.amount
    if latest_amount is None or latest_amount == 0:
        return None, False
    return latest_amount, False


def amount_for(rows: Iterable[BudgetRow], month: date) -> int | None:
    return budget_for(rows, month)[0]


def budget_state(spent: int, amount: int | None) -> BudgetState | None:
    if amount is None:
        return None
    if spent > amount:
        return BudgetState.OVER
    if spent == amount:
        return BudgetState.USED_UP
    if spent * 100 >= amount * 80:
        return BudgetState.LOW
    return BudgetState.OK


def budget_status_text(state: BudgetState | None, left: int | None, *, minor_units: int) -> str:
    """Words for a budget state on the budgets page and the month report."""
    if state is None or left is None:
        return "—"
    match state:
        case BudgetState.OK:
            return f"Còn {display_amount(left, minor_units=minor_units)}"
        case BudgetState.LOW:
            return f"Sắp hết, còn {display_amount(left, minor_units=minor_units)}"
        case BudgetState.USED_UP:
            return "Vừa hết"
        case BudgetState.OVER:
            return f"Vượt {display_amount(-left, minor_units=minor_units)}"


def budget_notice_text(
    *,
    category_name: str,
    month: date,
    spent: int,
    amount: int,
    left: int,
    state: BudgetState,
    minor_units: int,
    code: str,
) -> str | None:
    """Line shown after saving a Chi transaction when a budget reaches 80% or more."""
    if state is BudgetState.OK:
        return None
    spent_text = display_amount(spent, minor_units=minor_units)
    amount_text = display_amount(amount, minor_units=minor_units)
    prefix = f"{category_name} tháng {month:%m/%Y}: đã chi {spent_text} trên {amount_text} {code}"
    match state:
        case BudgetState.LOW:
            return f"{prefix}, còn {display_amount(left, minor_units=minor_units)}."
        case BudgetState.USED_UP:
            return f"{prefix}, vừa hết."
        case BudgetState.OVER:
            return f"{prefix}, vượt {display_amount(-left, minor_units=minor_units)}."


def passed_budgets_text(names: Sequence[str]) -> str | None:
    if not names:
        return None
    shown = ", ".join(names[:MAX_HOME_PASSED])
    extra = len(names) - MAX_HOME_PASSED
    if extra > 0:
        return f"Vượt ngân sách tháng này: {shown} và {extra} danh mục khác."
    return f"Vượt ngân sách tháng này: {shown}."


def _category_children(categories: Sequence[Category]) -> dict[UUID, list[UUID]]:
    children: dict[UUID, list[UUID]] = defaultdict(list)
    for cat in categories:
        if cat.parent_id is not None:
            children[cat.parent_id].append(cat.pk)
    return children


def _rollup(category: Category, direct: dict[UUID, int], children: dict[UUID, list[UUID]]) -> int:
    own = direct.get(category.pk, 0)
    if category.parent_id is not None:
        return own
    return own + sum(direct.get(child_id, 0) for child_id in children.get(category.pk, ()))


def budget_page(*, mode: PrivacyMode, month: date, currency_id: UUID) -> BudgetPage:
    prev_month = offset_month(month, -1)
    end_of_month = month_last(month)
    with transaction.atomic():
        currency = selectors.get_currency(currency_id, mode=mode)
        categories = selectors.list_categories(flow=CategoryFlow.EXPENSE)
        rows_by_cat: dict[UUID, list[BudgetRow]] = defaultdict(list)
        for row in selectors.budget_rows(mode=mode).filter(
            currency_id=currency.pk, month__lte=month
        ):
            rows_by_cat[row.category_id].append(row)
        spent_rows = (
            selectors.ledger_rows(mode=mode)
            .filter(
                flow=LedgerFlow.EXPENSE,
                wallet__currency_id=currency.pk,
                occurred_on__range=(prev_month, end_of_month),
            )
            .order_by()
            .values("category_id")
            .annotate(
                current=Sum("amount", filter=Q(occurred_on__gte=month)),
                previous=Sum("amount", filter=Q(occurred_on__lt=month)),
            )
        )
        direct_current: dict[UUID, int] = {}
        direct_previous: dict[UUID, int] = {}
        for item in spent_rows:
            cat_id = item["category_id"]
            if cat_id is not None:
                direct_current[cat_id] = item["current"] or 0
                direct_previous[cat_id] = item["previous"] or 0

    children = _category_children(categories)
    lines: list[BudgetLine] = []
    root_has_budget: set[UUID] = set()
    for cat in categories:
        amount, only_this_month = budget_for(rows_by_cat.get(cat.pk, ()), month)
        if cat.parent_id is None and amount is not None:
            root_has_budget.add(cat.pk)
        spent = _rollup(cat, direct_current, children)
        spent_before = _rollup(cat, direct_previous, children)
        left = None if amount is None else amount - spent
        state = budget_state(spent, amount)
        lines.append(
            BudgetLine(
                category_id=cat.pk,
                name=cat.name,
                parent_id=cat.parent_id,
                amount=amount,
                only_this_month=only_this_month,
                spent=spent,
                left=left,
                state=state,
                spent_before=spent_before,
            )
        )

    counted = [
        line
        for line in lines
        if line.amount is not None
        and (line.parent_id is None or line.parent_id not in root_has_budget)
    ]
    if counted:
        total_amount = sum(line.amount for line in counted if line.amount is not None)
        total_spent = sum(line.spent for line in counted)
        total_before = sum(line.spent_before for line in counted)
        total_left = total_amount - total_spent
        total = BudgetTotal(
            amount=total_amount,
            spent=total_spent,
            left=total_left,
            state=budget_state(total_spent, total_amount),
            spent_before=total_before,
        )
    else:
        total = BudgetTotal(amount=None, spent=0, left=None, state=None, spent_before=0)

    return BudgetPage(
        month=month,
        currency=BudgetCurrency(
            id=currency.pk, code=currency.code, minor_units=currency.minor_units
        ),
        lines=tuple(lines),
        total=total,
    )


def month_expense_budgets(*, mode: PrivacyMode, month: date) -> dict[str, dict[UUID, int]]:
    """Effective expense budgets for `month`, grouped by currency code then category id."""
    grouped: dict[str, dict[UUID, list[BudgetRow]]] = defaultdict(lambda: defaultdict(list))
    for row in selectors.budget_rows(mode=mode).filter(month__lte=month):
        grouped[row.currency.code][row.category_id].append(row)
    result: dict[str, dict[UUID, int]] = {}
    for code, by_cat in grouped.items():
        active: dict[UUID, int] = {}
        for cat_id, rows in by_cat.items():
            amount = amount_for(rows, month)
            if amount is not None:
                active[cat_id] = amount
        if active:
            result[code] = active
    return result


def entry_budget_notices(entry_id: UUID, *, mode: PrivacyMode) -> tuple[BudgetNotice, ...]:
    """Budget notices after adding or changing a Chi transaction."""
    with transaction.atomic():
        entry = selectors.get_ledger_entry(entry_id, mode=mode)
        if entry.flow != LedgerFlow.EXPENSE or entry.category is None:
            return ()
        currency = entry.wallet.currency
        month = entry.occurred_on.replace(day=1)
        targets = (
            (entry.category,)
            if entry.category.parent is None
            else (entry.category, entry.category.parent)
        )
        rows_by_cat: dict[UUID, list[BudgetRow]] = defaultdict(list)
        for row in selectors.budget_rows(mode=mode).filter(
            currency_id=currency.pk,
            category_id__in=[target.pk for target in targets],
            month__lte=month,
        ):
            rows_by_cat[row.category_id].append(row)
        active = [
            (target, amount)
            for target in targets
            if (amount := amount_for(rows_by_cat.get(target.pk, ()), month)) is not None
        ]
        if not active:
            return ()
        base = selectors.ledger_rows(mode=mode).filter(
            flow=LedgerFlow.EXPENSE,
            wallet__currency_id=currency.pk,
            occurred_on__range=(month, month_last(month)),
        )
        notices: list[BudgetNotice] = []
        for target, amount in active:
            spent = (
                selectors.filter_ledger_category(base, target.pk)
                .order_by()
                .aggregate(total=Sum("amount"))["total"]
                or 0
            )
            state = budget_state(spent, amount)
            if state is None:
                continue
            text = budget_notice_text(
                category_name=category_path(target),
                month=month,
                spent=spent,
                amount=amount,
                left=amount - spent,
                state=state,
                minor_units=currency.minor_units,
                code=currency.code,
            )
            if text is not None:
                notices.append(BudgetNotice(text=text, is_over=state is BudgetState.OVER))
        return tuple(notices)


def passed_budgets(*, mode: PrivacyMode, month: date) -> PassedBudgets:
    """Categories over budget in `month`: VND first, then by code, tree order, deduplicated."""
    with transaction.atomic():
        by_currency: dict[tuple[str, UUID], dict[UUID, list[BudgetRow]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for row in selectors.budget_rows(mode=mode).filter(month__lte=month):
            by_currency[row.currency.code, row.currency_id][row.category_id].append(row)
        if not by_currency:
            return PassedBudgets(names=(), first_currency_id=None)

        active: dict[tuple[str, UUID], dict[UUID, int]] = {}
        for key, by_cat in by_currency.items():
            amounts = {
                cat_id: amt
                for cat_id, rows in by_cat.items()
                if (amt := amount_for(rows, month)) is not None
            }
            if amounts:
                active[key] = amounts
        if not active:
            return PassedBudgets(names=(), first_currency_id=None)

        currency_ids = [cur_id for _, cur_id in active]
        spent_rows = (
            selectors.ledger_rows(mode=mode)
            .filter(
                flow=LedgerFlow.EXPENSE,
                wallet__currency_id__in=currency_ids,
                occurred_on__range=(month, month_last(month)),
            )
            .order_by()
            .values("wallet__currency_id", "category_id")
            .annotate(total=Sum("amount"))
            .values_list("wallet__currency_id", "category_id", "total")
        )
        direct_by_cur: dict[UUID, dict[UUID, int]] = defaultdict(dict)
        for cur_id, cat_id, total in spent_rows:
            if cat_id is not None:
                direct_by_cur[cur_id][cat_id] = total or 0

        categories = selectors.list_categories(flow=CategoryFlow.EXPENSE)

    children = _category_children(categories)
    names: list[str] = []
    seen: set[UUID] = set()
    first_currency_id: UUID | None = None
    ordered_currencies = sorted(active, key=lambda key: (key[0] != DEFAULT_CURRENCY_CODE, key[0]))
    for key in ordered_currencies:
        _, cur_id = key
        amounts = active[key]
        direct = direct_by_cur.get(cur_id, {})
        for cat in categories:
            amount = amounts.get(cat.pk)
            if amount is None:
                continue
            if _rollup(cat, direct, children) > amount:
                if first_currency_id is None:
                    first_currency_id = cur_id
                if cat.pk not in seen:
                    seen.add(cat.pk)
                    names.append(category_path(cat))
    return PassedBudgets(names=tuple(names), first_currency_id=first_currency_id)
