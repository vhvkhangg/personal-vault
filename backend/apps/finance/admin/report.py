"""Admin monthly report view mixin for `LedgerEntryAdmin`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone

from apps.finance import reports, selectors
from apps.finance.models import LedgerEntry
from apps.vault import services as vault
from shared.privacy import request_mode

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    _LedgerAdminBase = admin.ModelAdmin[LedgerEntry]
else:
    _LedgerAdminBase = object


class LedgerReportAdminMixin(_LedgerAdminBase):
    """Adds the monthly report view to `LedgerEntryAdmin`."""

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
        latest = min(today.replace(day=1), reports.LAST_REPORT_MONTH)
        message = ""
        try:
            month = reports.parse_report_month(request.GET.get("month"), today=today)
        except reports.InvalidReportMonth as exc:
            month = latest
            message = exc.public_message

        mode = request_mode(request)
        report = reports.monthly_report(mode=mode, month=month)
        context = {
            **self.admin_site.each_context(request),
            "title": f"Báo cáo tháng {month:%m/%Y}",
            "report": report,
            "has_wallets": bool(report.currencies) or selectors.wallet_rows(mode=mode).exists(),
            "month": month,
            "earliest_month": reports.FIRST_REPORT_MONTH,
            "latest_month": latest,
            "refusal_message": message,
        }
        return TemplateResponse(request, "finance/ledger_report.html", context)
