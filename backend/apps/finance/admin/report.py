"""Admin report view mixin for `LedgerEntryAdmin`."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone

from apps.finance import periods, reports, selectors
from apps.finance.models import FIRST_OPENED_ON, LAST_OPENED_ON, LedgerEntry
from apps.vault import services as vault
from shared.privacy import request_mode

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    _LedgerAdminBase = admin.ModelAdmin[LedgerEntry]
else:
    _LedgerAdminBase = object


def _form_values(
    period: periods.Period,
    *,
    today: date,
    requested_date: str | None,
    refused: bool,
) -> dict[str, str]:
    latest = min(today, LAST_OPENED_ON)
    default_months = periods.default_period(periods.PeriodKind.MONTHS, today=today)
    values = {
        "date": latest.isoformat(),
        "month": f"{latest:%Y-%m}",
        "from": f"{default_months.first:%Y-%m}",
        "to": f"{default_months.last:%Y-%m}",
        "year": f"{latest:%Y}",
    }
    if refused:
        return values
    match period.kind:
        case periods.PeriodKind.WEEK:
            values["date"] = requested_date or latest.isoformat()
        case periods.PeriodKind.MONTH:
            values["month"] = f"{period.first:%Y-%m}"
        case periods.PeriodKind.MONTHS:
            values["from"] = f"{period.first:%Y-%m}"
            values["to"] = f"{period.last:%Y-%m}"
        case periods.PeriodKind.YEAR:
            values["year"] = f"{period.first:%Y}"
    return values


class LedgerReportAdminMixin(_LedgerAdminBase):
    """Adds the report view to `LedgerEntryAdmin`."""

    def get_urls(self) -> list[URLPattern]:
        report = path(
            "report/", self.admin_site.admin_view(self.report_view), name="finance_ledger_report"
        )
        return [report, *super().get_urls()]

    def report_view(self, request: HttpRequest) -> HttpResponse:
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied

        today = timezone.localdate(vault.clock.now())
        latest = min(today, LAST_OPENED_ON)
        raw_kind = request.GET.get("kind")
        message = ""
        refused_year = None  # as typed, to stay in its box and be mended there
        try:
            kind = periods.PeriodKind(raw_kind) if raw_kind else periods.PeriodKind.MONTH
            period = periods.parse_period(kind, request.GET, today=today)
        except ValueError:
            period = periods.default_period(periods.PeriodKind.MONTH, today=today)
            message = periods.InvalidReportMonth.public_message
        except periods.InvalidReportPeriod as exc:
            period = periods.default_period(periods.PeriodKind.MONTH, today=today)
            message = exc.public_message
            if isinstance(exc, periods.InvalidReportYear):
                refused_year = request.GET["year"]

        mode = request_mode(request)
        report = reports.report_with_budgets(mode=mode, period=period, today=today)
        previous_period = period.previous(today=today)
        next_period = period.next(today=today)
        form_values = _form_values(
            period,
            today=today,
            requested_date=request.GET.get("date"),
            refused=bool(message),
        )
        chosen_kind = period.kind
        if refused_year is not None:
            chosen_kind, form_values["year"] = periods.PeriodKind.YEAR, refused_year
        context = {
            **self.admin_site.each_context(request),
            "title": period.title,
            "report": report,
            "period": period,
            "has_wallets": bool(report.currencies) or selectors.wallet_rows(mode=mode).exists(),
            "kind_choices": periods.PERIOD_KIND_CHOICES,
            "chosen_kind": chosen_kind,
            "form_values": form_values,
            "earliest_date": FIRST_OPENED_ON,
            "latest_date": latest,
            "previous_url": f"?{urlencode(previous_period.query_params())}"
            if previous_period is not None
            else "",
            "next_url": f"?{urlencode(next_period.query_params())}"
            if next_period is not None
            else "",
            "is_week": period.kind is periods.PeriodKind.WEEK,
            "is_month": period.kind is periods.PeriodKind.MONTH,
            "refusal_message": message,
        }
        return TemplateResponse(request, "finance/ledger_report.html", context)
