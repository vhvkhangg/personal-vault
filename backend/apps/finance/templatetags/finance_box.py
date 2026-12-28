"""The "Tài chính" box on the admin home page (docs/modules/budgets-repeats-mail.md)."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from django import template
from django.urls import reverse
from django.utils import timezone

from apps.finance import budgets, selectors
from apps.vault import services as vault
from shared.privacy import request_mode

register = template.Library()


@dataclass(frozen=True, slots=True)
class FinanceBoxLine:
    text: str
    url: str


@register.inclusion_tag("finance/finance_box.html", takes_context=True)
def finance_box(context: template.Context) -> dict[str, object]:
    request = context["request"]
    user = request.user
    if not (
        user.has_perm("finance.view_ledgerentry") or user.has_perm("finance.change_ledgerentry")
    ):
        return {"lines": ()}
    mode = request_mode(request)
    month = timezone.localdate(vault.clock.now()).replace(day=1)
    passed = budgets.passed_budgets(mode=mode, month=month)
    text = budgets.passed_budgets_text(passed.names)
    if text is None:
        return {"lines": ()}
    url = reverse("admin:finance_ledger_budgets")
    if passed.first_currency_id is not None:
        default_id = selectors.default_currency(mode=mode).pk
        if passed.first_currency_id != default_id:
            url = f"{url}?{urlencode({'currency': str(passed.first_currency_id)})}"
    return {"lines": (FinanceBoxLine(text=text, url=url),)}
