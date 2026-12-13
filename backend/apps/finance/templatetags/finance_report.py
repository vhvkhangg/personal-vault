from django import template

from apps.finance.reports import CurrencyBlock
from shared.money import display_amount

register = template.Library()


@register.filter
def report_amount(value: int, block: CurrencyBlock) -> str:
    return f"{display_amount(value, minor_units=block.minor_units)} {block.code}"
