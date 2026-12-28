"""Admin budgets view mixin for `LedgerEntryAdmin`."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import TYPE_CHECKING
from urllib.parse import urlencode
from uuid import UUID

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    QueryDict,
)
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone

from apps.finance import budgets, selectors, services
from apps.finance.models import FIRST_BUDGET_MONTH, CategoryFlow, LedgerEntry
from apps.finance.periods import offset_month
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import STALE_CHECK_FIELD, record_token
from apps.vault.models import Currency
from shared.money import display_amount, format_amount
from shared.privacy import PrivacyMode, request_mode

SCOPE_FROM_HERE = "from_here"
SCOPE_ONLY_THIS_MONTH = "only_this_month"

BUDGETS_UNCHANGED_MESSAGE = "Ngân sách không có gì thay đổi."
BUDGETS_STALE_MESSAGE = (
    "Ngân sách đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra "
    "nên chưa lưu gì. Đây là bản mới nhất: xem lại rồi lưu."
)

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    _LedgerAdminBase = admin.ModelAdmin[LedgerEntry]
else:
    _LedgerAdminBase = object


@dataclass(frozen=True, slots=True)
class _BudgetRowView:
    category_id: UUID
    name: str
    aria_label: str
    is_child: bool
    input_value: str
    amount_display: str
    only_this_month: bool
    spent_display: str
    status_text: str
    spent_before_display: str
    error: str


@dataclass(frozen=True, slots=True)
class _BudgetTotalView:
    amount_display: str
    spent_display: str
    status_text: str
    spent_before_display: str


def _single_post_value(post: QueryDict, key: str) -> str | None:
    values = post.getlist(key)
    return values[0] if len(values) == 1 else None


def _parse_currency(raw: str | None, *, mode: PrivacyMode) -> Currency | None:
    if not raw:
        return None
    try:
        currency_id = UUID(raw)
    except ValueError:
        return None
    try:
        return selectors.get_currency(currency_id, mode=mode)
    except vault_reads.ReferenceNotFound:
        return None


def _budgets_token(
    *,
    month: date,
    current_month: date,
    currency_id: UUID,
    mode: PrivacyMode,
) -> str:
    categories = selectors.list_categories(flow=CategoryFlow.EXPENSE)
    rows = selectors.budget_rows(mode=mode).filter(currency_id=currency_id).order_by("pk")
    payload = [
        month.isoformat(),
        current_month.isoformat(),
        str(currency_id),
        record_token(categories),
        record_token(rows),
    ]
    return sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def _page_query(month: date, currency: Currency, *, default_currency_id: UUID) -> str:
    params: dict[str, str] = {"month": f"{month:%Y-%m}"}
    if currency.pk != default_currency_id:
        params["currency"] = str(currency.pk)
    return f"?{urlencode(params)}"


class LedgerBudgetsAdminMixin(_LedgerAdminBase):
    """Adds the monthly budgets page (`ledgerentry/budgets/`) to `LedgerEntryAdmin`."""

    def get_urls(self) -> list[URLPattern]:
        budgets_url = path(
            "budgets/",
            self.admin_site.admin_view(self.budgets_view),
            name="finance_ledger_budgets",
        )
        return [budgets_url, *super().get_urls()]

    def _render_budgets_page(
        self,
        request: HttpRequest,
        *,
        mode: PrivacyMode,
        today: date,
        month: date,
        currency: Currency,
        refusal_message: str = "",
        typed: dict[UUID, str] | None = None,
        errors: dict[UUID, str] | None = None,
        only_this_month: bool = False,
    ) -> TemplateResponse:
        current_month, latest_month = budgets.editable_month_bounds(today=today)
        with transaction.atomic():
            default_cur = selectors.default_currency(mode=mode)
            currencies = selectors.budget_currencies(mode=mode)
            if all(row.pk != currency.pk for row in currencies):
                currencies = sorted(
                    [*currencies, currency],
                    key=lambda row: (row.pk != default_cur.pk, row.code),
                )
            page = budgets.budget_page(mode=mode, month=month, currency_id=currency.pk)
            can_edit = budgets.is_editable_month(month, today=today) and self.has_change_permission(
                request
            )
            token = (
                _budgets_token(
                    month=month, current_month=current_month, currency_id=currency.pk, mode=mode
                )
                if can_edit
                else ""
            )

        units = page.currency.minor_units
        by_id = {line.category_id: line for line in page.lines}
        row_views: list[_BudgetRowView] = []
        for line in page.lines:
            parent = by_id.get(line.parent_id) if line.parent_id is not None else None
            aria_label = f"{parent.name} \u203a {line.name}" if parent is not None else line.name
            default_input = (
                "" if line.amount is None else format_amount(line.amount, minor_units=units)
            )
            row_views.append(
                _BudgetRowView(
                    category_id=line.category_id,
                    name=line.name,
                    aria_label=aria_label,
                    is_child=line.parent_id is not None,
                    input_value=(
                        typed[line.category_id]
                        if typed is not None and line.category_id in typed
                        else default_input
                    ),
                    amount_display=(
                        "—"
                        if line.amount is None
                        else display_amount(line.amount, minor_units=units)
                    ),
                    only_this_month=line.only_this_month,
                    spent_display=display_amount(line.spent, minor_units=units),
                    status_text=budgets.budget_status_text(
                        line.state, line.left, minor_units=units
                    ),
                    spent_before_display=display_amount(line.spent_before, minor_units=units),
                    error=errors.get(line.category_id, "") if errors is not None else "",
                )
            )

        total = page.total
        total_view = _BudgetTotalView(
            amount_display=(
                "—" if total.amount is None else display_amount(total.amount, minor_units=units)
            ),
            spent_display=display_amount(total.spent, minor_units=units),
            status_text=budgets.budget_status_text(total.state, total.left, minor_units=units),
            spent_before_display=display_amount(total.spent_before, minor_units=units),
        )

        previous_month = offset_month(month, -1) if month > FIRST_BUDGET_MONTH else None
        next_month = offset_month(month, 1) if month < latest_month else None
        show_currency = len(currencies) > 1 or currency.pk != default_cur.pk
        context = {
            **self.admin_site.each_context(request),
            "title": f"Ngân sách tháng {month:%m/%Y}",
            "month": month,
            "month_value": f"{month:%Y-%m}",
            "earliest_month": FIRST_BUDGET_MONTH,
            "latest_month": latest_month,
            "currency": currency,
            "currencies": currencies,
            "show_currency": show_currency,
            "rows": row_views,
            "total": total_view,
            "can_edit": can_edit,
            "token": token,
            "only_this_month": only_this_month,
            "previous_url": (
                _page_query(previous_month, currency, default_currency_id=default_cur.pk)
                if previous_month is not None
                else ""
            ),
            "next_url": (
                _page_query(next_month, currency, default_currency_id=default_cur.pk)
                if next_month is not None
                else ""
            ),
            "refusal_message": refusal_message,
        }
        return TemplateResponse(request, "finance/ledger_budgets.html", context)

    def budgets_view(self, request: HttpRequest) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            mode = request_mode(request)
            today = timezone.localdate(vault.clock.now())
            current_month, _ = budgets.editable_month_bounds(today=today)
            refusal_message = ""
            try:
                month = budgets.parse_budget_month(request.GET.get("month"), today=today)
            except budgets.InvalidBudgetMonth as error:
                month = current_month
                refusal_message = error.public_message
            currency = _parse_currency(
                request.GET.get("currency"), mode=mode
            ) or selectors.default_currency(mode=mode)
            return self._render_budgets_page(
                request,
                mode=mode,
                today=today,
                month=month,
                currency=currency,
                refusal_message=refusal_message,
            )

        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        mode = request_mode(request)
        now = vault.clock.now()
        today = timezone.localdate(now)
        current_month, latest_month = budgets.editable_month_bounds(today=today)
        base_url = reverse("admin:finance_ledger_budgets")

        with transaction.atomic():
            raw_month = _single_post_value(request.POST, "month")
            posted_month = None if raw_month is None else budgets.parse_month_day(raw_month)
            if posted_month is None:
                messages.error(request, services.InvalidBudgetMonth.public_message)
                return HttpResponseRedirect(base_url)
            posted_currency = _parse_currency(
                _single_post_value(request.POST, "currency"), mode=mode
            )
            if posted_currency is None:
                messages.error(request, services.InvalidBudgetValue.public_message)
                return HttpResponseRedirect(base_url)
            default_cur = selectors.default_currency(mode=mode)

            expected = _budgets_token(
                month=posted_month,
                current_month=current_month,
                currency_id=posted_currency.pk,
                mode=mode,
            )
            if _single_post_value(request.POST, STALE_CHECK_FIELD) != expected:
                messages.warning(request, BUDGETS_STALE_MESSAGE)
                target_month = posted_month if posted_month <= latest_month else current_month
                return HttpResponseRedirect(
                    base_url
                    + _page_query(target_month, posted_currency, default_currency_id=default_cur.pk)
                )

            if not budgets.is_editable_month(posted_month, today=today):
                messages.error(request, services.InvalidBudgetMonth.public_message)
                return HttpResponseRedirect(
                    base_url
                    + _page_query(
                        current_month, posted_currency, default_currency_id=default_cur.pk
                    )
                )

            raw_scope = _single_post_value(request.POST, "scope")
            if raw_scope not in (SCOPE_FROM_HERE, SCOPE_ONLY_THIS_MONTH):
                messages.error(request, services.InvalidBudgetValue.public_message)
                return HttpResponseRedirect(
                    base_url
                    + _page_query(posted_month, posted_currency, default_currency_id=default_cur.pk)
                )
            only_this_month = raw_scope == SCOPE_ONLY_THIS_MONTH

            categories = selectors.list_categories(flow=CategoryFlow.EXPENSE)
            typed: dict[UUID, str] = {}
            errors: dict[UUID, str] = {}
            for cat in categories:
                raw_value = _single_post_value(request.POST, f"amount_{cat.pk}")
                if raw_value is None:
                    messages.error(request, services.InvalidBudgetValue.public_message)
                    return HttpResponseRedirect(
                        base_url
                        + _page_query(
                            posted_month, posted_currency, default_currency_id=default_cur.pk
                        )
                    )
                typed[cat.pk] = raw_value
                try:
                    services.check_budget_amount(raw_value, currency=posted_currency)
                except (services.InvalidBudgetAmount, services.FinanceAmountOutOfRange) as error:
                    errors[cat.pk] = error.public_message

            if errors:
                return self._render_budgets_page(
                    request,
                    mode=mode,
                    today=today,
                    month=posted_month,
                    currency=posted_currency,
                    typed=typed,
                    errors=errors,
                    only_this_month=only_this_month,
                )

            result = services.set_budgets(
                mode=mode,
                now=now,
                month=posted_month,
                currency_id=posted_currency.pk,
                amounts=typed,
                only_this_month=only_this_month,
            )

        if result.changed == 0:
            messages.info(request, BUDGETS_UNCHANGED_MESSAGE)
        else:
            messages.success(request, f"Đã lưu ngân sách tháng {posted_month:%m/%Y}.")
            for kept in result.kept:
                messages.info(
                    request,
                    f"Tháng {kept.month:%m/%Y} đã có ngân sách riêng cho "
                    f"{kept.category_name} nên giữ nguyên.",
                )
        return HttpResponseRedirect(
            base_url
            + _page_query(posted_month, posted_currency, default_currency_id=default_cur.pk)
        )
