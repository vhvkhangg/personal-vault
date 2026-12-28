from django import template

from apps.finance.budgets import budget_status_text
from apps.finance.reports import CategoryLine, CurrencyBlock
from shared.money import display_amount

register = template.Library()


@register.filter
def report_amount(value: int, block: CurrencyBlock) -> str:
    return f"{display_amount(value, minor_units=block.minor_units)} {block.code}"


@register.filter
def report_budget_left(line: CategoryLine, block: CurrencyBlock) -> str:
    return budget_status_text(line.budget_state, line.budget_left, minor_units=block.minor_units)
