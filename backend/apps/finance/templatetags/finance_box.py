"""The "Tài chính" box on the admin home page (docs/modules/budgets-repeats-mail.md)."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from django import template
from django.urls import reverse
from django.utils import timezone

from apps.finance import budgets, mails, recurring, selectors, services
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
    now = vault.clock.now()
    today = timezone.localdate(now)
    month = today.replace(day=1)
    lines: list[FinanceBoxLine] = []

    passed = budgets.passed_budgets(mode=mode, month=month)
    text = budgets.passed_budgets_text(passed.names)
    if text is not None:
        url = reverse("admin:finance_ledger_budgets")
        if passed.first_currency_id is not None:
            default_id = selectors.default_currency(mode=mode).pk
            if passed.first_currency_id != default_id:
                url = f"{url}?{urlencode({'currency': str(passed.first_currency_id)})}"
        lines.append(FinanceBoxLine(text=text, url=url))

    due_count = recurring.count_review_rows(mode=mode, today=today) + mails.count_waiting_mails(
        mode=mode
    )
    if due_count > 0:
        lines.append(
            FinanceBoxLine(
                text=f"{due_count} khoản cần xem lại.",
                url=reverse("admin:finance_ledger_review"),
            )
        )

    mail_state = services.connection_state(now=now)
    if mail_state.home_message:
        lines.append(
            FinanceBoxLine(
                text=mail_state.home_message,
                url=reverse("admin:finance_ledger_mail"),
            )
        )

    return {"lines": tuple(lines)}
