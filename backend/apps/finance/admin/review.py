"""Admin review view mixin ('Cần xem lại') for `LedgerEntryAdmin`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any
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
)
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone

from apps.finance import displays, mails, recurring, services
from apps.finance.admin.helpers import notify_entry_budgets, single_value
from apps.finance.admin.mails import PostedMailRow, mail_review_context
from apps.finance.models import LedgerEntry
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import STALE_CHECK_FIELD
from shared.money import format_amount
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    _LedgerAdminBase = admin.ModelAdmin[LedgerEntry]
else:
    _LedgerAdminBase = object


@dataclass(frozen=True, slots=True)
class _LookAlikeView:
    id: UUID
    text: str


@dataclass(frozen=True, slots=True)
class _ReviewRowView:
    recurring_id: UUID
    due_on: str
    date_text: str
    name: str
    wallet_text: str
    category_text: str
    currency_code: str
    amount_input: str
    amount_display: str
    edit_url: str
    state: str
    look_alike: _LookAlikeView | None
    error: str


@dataclass(frozen=True, slots=True)
class _ComingRowView:
    date_text: str
    name: str
    wallet_text: str
    category_text: str
    amount_display: str


def _parse_uuid(raw: str | None) -> UUID | None:
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError:
        return None


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw or len(raw) != 10:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


class LedgerReviewAdminMixin(_LedgerAdminBase):
    """Adds the 'Cần xem lại' page (`ledgerentry/review/`) and changelist count."""

    def get_urls(self) -> list[URLPattern]:
        review = path(
            "review/",
            self.admin_site.admin_view(self.review_view),
            name="finance_ledger_review",
        )
        return [review, *super().get_urls()]

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        mode = request_mode(request)
        today = timezone.localdate(vault.clock.now())
        review_count = recurring.count_review_rows(mode=mode, today=today) + (
            mails.count_waiting_mails(mode=mode)
        )
        return super().changelist_view(
            request, {"review_count": review_count, **(extra_context or {})}
        )

    def _render_review_page(
        self,
        request: HttpRequest,
        *,
        mode: PrivacyMode,
        today: date,
        typed_amounts: dict[tuple[UUID, date], str] | None = None,
        row_errors: dict[tuple[UUID, date], str] | None = None,
        mail_posted: Mapping[UUID, PostedMailRow] | None = None,
        tail_wallets: Mapping[str, str] | None = None,
    ) -> TemplateResponse:
        review = recurring.review_rows(mode=mode, today=today)
        coming = recurring.coming_rows(mode=mode, today=today)
        add_url = reverse("admin:finance_ledgerentry_add")

        row_views: list[_ReviewRowView] = []
        for row in review.rows:
            repeat = row.recurring
            currency = repeat.wallet.currency
            default_input = (
                ""
                if repeat.amount is None
                else format_amount(repeat.amount, minor_units=currency.minor_units)
            )
            key = (repeat.pk, row.due_on)
            amount_input = (
                typed_amounts[key]
                if typed_amounts is not None and key in typed_amounts
                else default_input
            )
            edit_query = urlencode(
                {"repeat": str(repeat.pk), "due": row.due_on.isoformat(), "state": row.state}
            )
            look_alike = (
                _LookAlikeView(id=row.look_alike.pk, text=displays.look_alike_text(row.look_alike))
                if row.look_alike is not None
                else None
            )
            row_views.append(
                _ReviewRowView(
                    recurring_id=repeat.pk,
                    due_on=row.due_on.isoformat(),
                    date_text=f"{row.due_on:%d/%m/%Y}",
                    name=repeat.name,
                    wallet_text=displays.wallet_text(repeat),
                    category_text=displays.category_text(repeat),
                    currency_code=currency.code,
                    amount_input=amount_input,
                    amount_display=displays.recurring_amount_text(repeat),
                    edit_url=f"{add_url}?{edit_query}",
                    state=row.state,
                    look_alike=look_alike,
                    error=row_errors.get(key, "") if row_errors is not None else "",
                )
            )

        coming_views = tuple(
            _ComingRowView(
                date_text=f"{item.due_on:%d/%m/%Y}",
                name=item.recurring.name,
                wallet_text=displays.wallet_text(item.recurring),
                category_text=displays.category_text(item.recurring),
                amount_display=displays.recurring_amount_text(item.recurring),
            )
            for item in coming
        )

        can_change = self.has_change_permission(request)
        can_add = self.has_add_permission(request)
        context = {
            **self.admin_site.each_context(request),
            **mail_review_context(
                request,
                mode=mode,
                can_change=can_change,
                can_add=can_add,
                posted=mail_posted,
                tail_wallets=tail_wallets,
            ),
            "title": "Cần xem lại",
            "rows": tuple(row_views),
            "total": review.total,
            "coming": coming_views,
            "can_change": can_change,
            "can_add": can_add,
        }
        return TemplateResponse(request, "finance/ledger_review.html", context)

    def review_view(self, request: HttpRequest) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            mode = request_mode(request)
            today = timezone.localdate(vault.clock.now())
            return self._render_review_page(request, mode=mode, today=today)
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        mode = request_mode(request)
        now = vault.clock.now()
        today = timezone.localdate(now)
        review_url = reverse("admin:finance_ledger_review")

        recurring_id = _parse_uuid(single_value(request.POST, "recurring_id"))
        due_on = _parse_iso_date(single_value(request.POST, "due_on"))
        token = single_value(request.POST, STALE_CHECK_FIELD)
        action = single_value(request.POST, "action")
        if action == "record" and not self.has_add_permission(request):
            raise PermissionDenied
        if (
            recurring_id is None
            or due_on is None
            or token is None
            or action
            not in (
                "record",
                "skip",
                "take",
            )
        ):
            messages.warning(request, services.TurnChangedMeanwhile.public_message)
            return HttpResponseRedirect(review_url)

        if action == "skip":
            try:
                services.skip_turn(recurring_id, due_on, mode=mode, now=now, expected_state=token)
            except recurring.RecurringNotFound, services.TurnChangedMeanwhile:
                messages.warning(request, services.TurnChangedMeanwhile.public_message)
                return HttpResponseRedirect(review_url)
            messages.success(request, "Đã bỏ qua lần này.")
            return HttpResponseRedirect(review_url)

        if action == "take":
            entry_id = _parse_uuid(single_value(request.POST, "entry_id"))
            if entry_id is None:
                messages.warning(request, services.TurnChangedMeanwhile.public_message)
                return HttpResponseRedirect(review_url)
            try:
                services.take_turn(
                    recurring_id,
                    due_on,
                    entry_id=entry_id,
                    mode=mode,
                    now=now,
                    expected_state=token,
                )
            except recurring.RecurringNotFound, services.TurnChangedMeanwhile:
                messages.warning(request, services.TurnChangedMeanwhile.public_message)
                return HttpResponseRedirect(review_url)
            except services.SuggestedEntryChanged as error:
                messages.warning(request, error.public_message)
                return HttpResponseRedirect(review_url)
            messages.success(request, "Đã gắn với giao dịch có sẵn.")
            return HttpResponseRedirect(review_url)

        raw_amount = single_value(request.POST, "amount")
        if raw_amount is None:
            messages.warning(request, services.TurnChangedMeanwhile.public_message)
            return HttpResponseRedirect(review_url)

        try:
            with transaction.atomic():
                repeat = recurring.get_recurring(recurring_id, mode=mode)
                turn = services.record_turn(
                    recurring_id,
                    due_on,
                    mode=mode,
                    now=now,
                    values={"amount": raw_amount},
                    expected_state=token,
                )
        except recurring.RecurringNotFound, services.TurnChangedMeanwhile:
            messages.warning(request, services.TurnChangedMeanwhile.public_message)
            return HttpResponseRedirect(review_url)
        except vault_reads.VaultError as error:
            key = (recurring_id, due_on)
            return self._render_review_page(
                request,
                mode=mode,
                today=today,
                typed_amounts={key: raw_amount},
                row_errors={key: error.public_message},
            )

        messages.success(request, f"Đã ghi “{repeat.name}” ngày {due_on:%d/%m/%Y}.")
        if turn.entry is not None:
            notify_entry_budgets(request, turn.entry.pk)
        return HttpResponseRedirect(review_url)
