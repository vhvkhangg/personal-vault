"""Monthly category budget writes for finance."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.finance import budgets, selectors
from apps.finance.budgets import InvalidBudgetMonth as InvalidBudgetMonth
from apps.finance.displays import category_path
from apps.finance.models import BUDGET_AMOUNT_MESSAGE, Budget, Category, CategoryFlow
from apps.finance.services.wallets import FinanceAmountOutOfRange
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Currency
from shared.money import AmountOutOfRange, InvalidAmount, parse_amount
from shared.privacy import PrivacyMode


class InvalidBudgetAmount(vault_reads.VaultError):
    public_message = BUDGET_AMOUNT_MESSAGE


class BudgetCategoryNotExpense(vault_reads.VaultError):
    public_message = "Chỉ danh mục Chi mới đặt được ngân sách."


class InvalidBudgetValue(vault_reads.VaultError):
    public_message = "Thông tin ngân sách không hợp lệ."


@dataclass(frozen=True, slots=True)
class KeptBudget:
    category_id: UUID
    category_name: str
    month: date


@dataclass(frozen=True, slots=True)
class SavedBudgets:
    changed: int
    kept: tuple[KeptBudget, ...]


def check_budget_amount(raw: object, *, currency: Currency) -> int | None:
    """Validate one budget box: empty/None -> None; else positive minor units under the limit."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise InvalidBudgetValue
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        parsed = parse_amount(cleaned, minor_units=currency.minor_units)
    except InvalidAmount:
        raise InvalidBudgetAmount from None
    except AmountOutOfRange:
        raise FinanceAmountOutOfRange from None
    if parsed <= 0:
        raise InvalidBudgetAmount
    return parsed


@transaction.atomic
def set_budgets(
    *,
    mode: PrivacyMode,
    now: datetime,
    month: date,
    currency_id: UUID,
    amounts: Mapping[UUID, str | None],
    only_this_month: bool = False,
) -> SavedBudgets:
    if not isinstance(month, date) or isinstance(month, datetime):
        raise InvalidBudgetMonth
    today = timezone.localdate(now)
    if not budgets.is_editable_month(month, today=today):
        raise InvalidBudgetMonth
    if not isinstance(only_this_month, bool):
        raise InvalidBudgetValue
    if not isinstance(currency_id, UUID):
        raise InvalidBudgetValue
    currency = selectors.get_currency(currency_id, mode=mode)

    resolved: list[tuple[Category, int | None]] = []
    for cat_id, raw in amounts.items():
        if not isinstance(cat_id, UUID):
            raise InvalidBudgetValue
        category = selectors.get_category(cat_id)
        if category.flow != CategoryFlow.EXPENSE:
            raise BudgetCategoryNotExpense
        parsed = check_budget_amount(raw, currency=currency)
        resolved.append((category, parsed))

    if not resolved:
        return SavedBudgets(changed=0, kept=())

    all_expense = selectors.list_categories(flow=CategoryFlow.EXPENSE)
    order = {cat.pk: pos for pos, cat in enumerate(all_expense)}
    resolved.sort(key=lambda item: order.get(item[0].pk, len(order)))

    existing_by_cat: dict[UUID, list[Budget]] = defaultdict(list)
    for row in selectors.budget_rows(mode=mode).filter(
        currency_id=currency.pk, category_id__in=[cat.pk for cat, _ in resolved]
    ):
        existing_by_cat[row.category_id].append(row)

    changed = 0
    kept: list[KeptBudget] = []
    for category, new_amount in resolved:
        cat_rows = existing_by_cat.get(category.pk, [])
        if new_amount == budgets.amount_for(cat_rows, month):
            continue
        stored = 0 if new_amount is None else new_amount
        existing = next((row for row in cat_rows if row.month == month), None)
        if only_this_month:
            amount_val = None if existing is None else existing.amount
            month_amount_val: int | None = stored
        else:
            amount_val = stored
            month_amount_val = None

        if existing is None:
            record_id = budgets.budget_record_id(category.pk, currency.pk, month)
            row = Budget(
                id=record_id,
                category=category,
                currency=currency,
                month=month,
                amount=amount_val,
                month_amount=month_amount_val,
            )
            vault.insert_record(
                row,
                rev=budgets.budget_rev(record_id, amount=amount_val, month_amount=month_amount_val),
            )
        else:
            existing.amount = amount_val
            existing.month_amount = month_amount_val
            vault.save_record(
                existing,
                fields=("amount", "month_amount"),
                rev=budgets.budget_rev(
                    existing.rev, amount=amount_val, month_amount=month_amount_val
                ),
            )
        changed += 1

        if not only_this_month:
            later = [row.month for row in cat_rows if row.month > month]
            if later:
                kept.append(
                    KeptBudget(
                        category_id=category.pk,
                        category_name=category_path(category),
                        month=min(later),
                    )
                )

    return SavedBudgets(changed=changed, kept=tuple(kept))
