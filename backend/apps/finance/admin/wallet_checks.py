"""Admin pages and wallet-list column for wallet checks (docs/modules/finance.md)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from apps.finance import checks, displays, duplicates, mails, selectors, services
from apps.finance.checks import CheckDetail, CheckResult, CheckState, Hint, HintReason
from apps.finance.models import LedgerEntry, LedgerFlow, Wallet
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.ids import made_at
from shared.money import display_amount
from shared.privacy import PrivacyMode, request_mode

LATEST_CHECK_ATTR = "_pv_latest_check"
WAITING_MAILS_ATTR = "_pv_waiting_mails"
CHECK_DELETED_MESSAGE = "Đã xóa lần đối chiếu."
SYNC_NOTE = "Dùng hai máy thì đồng bộ cả hai trước: máy kia có thể còn giao dịch chưa gửi."
SIGN_NOTE = (
    "Số vừa nhập đúng bằng số dư trong app nhưng ngược dấu. "
    "Thẻ tín dụng hay khoản nợ thì nhập số âm: xóa lần này rồi nhập lại."
)
ENTERED_AFTER_NOTE = (
    "Có giao dịch cùng ngày được ghi sau lần đối chiếu này nên số lệch có thể không còn đúng. "
    "Xem lại số dư thực tế rồi đối chiếu lại."
)
BEFORE_START_NOTE = "Ngày này trước ngày bắt đầu của ví nên không so được."
LATER_ENTRIES_HEADING = "Giao dịch cùng ngày ghi sau lúc khớp"

if TYPE_CHECKING:
    from django.contrib.admin.views.main import ChangeList
    from django.urls.resolvers import URLPattern

    _WalletAdminBase = admin.ModelAdmin[Wallet]
else:
    _WalletAdminBase = object


class WalletCheckForm(forms.Form):
    checked_on = forms.DateField(
        label="Ngày",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Ngày bạn xem số dư. Không sau hôm nay.",
    )
    balance = forms.CharField(
        label="Số dư thực tế",
        widget=forms.TextInput(attrs={"inputmode": "decimal", "autocomplete": "off"}),
        help_text=(
            "Số ngân hàng đang hiện, hoặc tiền mặt đếm được, ví dụ 1500000 (VND), 12.34 (USD). "
            "Thẻ tín dụng hay khoản nợ: số âm, ví dụ -2000000 khi còn nợ 2 triệu. "
            "Không dùng dấu ngăn hàng nghìn."
        ),
        error_messages={"required": services.InvalidWalletAmount.public_message},
    )


@dataclass(frozen=True, slots=True)
class _EntryRowView:
    date_text: str
    flow_text: str
    wallet_text: str
    category_text: str
    amount_text: str
    note: str
    entered_at: str
    hint_text: str
    change_url: str
    delete_url: str
    duplicate_url: str


@dataclass(frozen=True, slots=True)
class _HistoryRowView:
    url: str
    date_text: str
    balance_text: str
    result_text: str
    is_current: bool


@dataclass(frozen=True, slots=True)
class _DetailView:
    check_id: UUID
    date_text: str
    balance_text: str
    ledger_balance_text: str
    summary_text: str
    sync_note: str
    sign_note: str
    entered_after_note: str
    later_match_note: str
    closed_note: str
    missing_entry_url: str
    hints: tuple[_EntryRowView, ...]
    more_hints_note: str
    show_entries_section: bool
    entries_heading: str
    opening_balance_text: str
    more_entries_note: str
    entries: tuple[_EntryRowView, ...]


def _money(value: int, *, minor_units: int, code: str) -> str:
    return f"{display_amount(value, minor_units=minor_units)} {code}"


def _hint_text(hint: Hint) -> str:
    if hint.reason is HintReason.EXTRA:
        return "Bỏ giao dịch này thì khớp: có thể ghi thừa, nhầm ví, hoặc ngân hàng chưa tính."
    if hint.reason is HintReason.OTHER_WALLET:
        return "Đang ghi ở ví khác: chuyển sang ví này thì khớp."
    if hint.entry.flow == LedgerFlow.TRANSFER:
        return "Đổi chiều giao dịch này (đổi chỗ hai ví, và hai số tiền nếu khác tiền tệ) thì khớp."
    return "Đổi chiều giao dịch này (Chi thành Thu, hoặc ngược lại) thì khớp."


def _entry_row_view(
    entry: LedgerEntry,
    *,
    check_id: UUID,
    dup_ids: set[UUID],
    hint_text: str = "",
) -> _EntryRowView:
    created = made_at(entry.pk)
    entered_at = f"{timezone.localtime(created):%d/%m/%Y %H:%M}" if created else "—"
    duplicate_url = (
        f"{reverse('admin:finance_ledger_duplicates')}?entry={entry.pk}"
        if entry.pk in dup_ids
        else ""
    )
    delete_url = (
        ""
        if duplicate_url
        else f"{reverse('admin:finance_ledgerentry_delete', args=[entry.pk])}?check={check_id}"
    )
    change_url = f"{reverse('admin:finance_ledgerentry_change', args=[entry.pk])}?check={check_id}"
    return _EntryRowView(
        date_text=f"{entry.occurred_on:%d/%m/%Y}",
        flow_text=entry.get_flow_display(),
        wallet_text=displays.wallet_text(entry),
        category_text=displays.category_text(entry),
        amount_text=displays.amount_text(entry),
        note=entry.note,
        entered_at=entered_at,
        hint_text=hint_text,
        change_url=change_url,
        delete_url=delete_url,
        duplicate_url=duplicate_url,
    )


def _history_row_view(
    result: CheckResult, *, wallet: Wallet, current_id: UUID | None
) -> _HistoryRowView:
    units, code = wallet.currency.minor_units, wallet.currency.code
    if result.state is CheckState.MATCHED:
        result_text = "Khớp"
    elif result.state is CheckState.OFF and result.difference is not None:
        result_text = f"Lệch {_money(abs(result.difference), minor_units=units, code=code)}"
    else:
        result_text = "Trước ngày bắt đầu"
    return _HistoryRowView(
        url=reverse("admin:finance_wallet_check", args=[wallet.pk, result.check.pk]),
        date_text=f"{result.check.checked_on:%d/%m/%Y}",
        balance_text=_money(result.check.balance, minor_units=units, code=code),
        result_text=result_text,
        is_current=result.check.pk == current_id,
    )


def _detail_view(detail: CheckDetail, *, wallet: Wallet, dup_ids: set[UUID]) -> _DetailView:
    result = detail.result
    check = result.check
    units, code = wallet.currency.minor_units, wallet.currency.code
    balance_text = _money(check.balance, minor_units=units, code=code)
    date_text = f"{check.checked_on:%d/%m/%Y}"
    opening_balance_text = _money(wallet.opening_balance, minor_units=units, code=code)

    if result.state is CheckState.BEFORE_START:
        return _DetailView(
            check_id=check.pk,
            date_text=date_text,
            balance_text=balance_text,
            ledger_balance_text="",
            summary_text=BEFORE_START_NOTE,
            sync_note="",
            sign_note="",
            entered_after_note="",
            later_match_note="",
            closed_note="",
            missing_entry_url="",
            hints=(),
            more_hints_note="",
            show_entries_section=False,
            entries_heading="",
            opening_balance_text=opening_balance_text,
            more_entries_note="",
            entries=(),
        )

    entries = tuple(
        _entry_row_view(entry, check_id=check.pk, dup_ids=dup_ids) for entry in detail.entries
    )
    more_entries_note = (
        f"Đang hiện {len(entries)} giao dịch mới nhất trong {detail.entry_count}."
        if detail.entry_count > len(entries)
        else ""
    )

    if result.state is CheckState.MATCHED:
        return _DetailView(
            check_id=check.pk,
            date_text=date_text,
            balance_text=balance_text,
            ledger_balance_text="",
            summary_text="Khớp.",
            sync_note="",
            sign_note="",
            entered_after_note="",
            later_match_note="",
            closed_note="",
            missing_entry_url="",
            hints=(),
            more_hints_note="",
            show_entries_section=bool(entries),
            entries_heading=LATER_ENTRIES_HEADING if entries else "",
            opening_balance_text=opening_balance_text,
            more_entries_note=more_entries_note,
            entries=entries,
        )

    if result.ledger_balance is None or result.difference is None:
        raise ValueError("off wallet check requires ledger balance and difference")
    diff = result.difference
    diff_abs = _money(abs(diff), minor_units=units, code=code)
    summary_text = (
        f"Thực tế nhiều hơn app {diff_abs}: có thể thiếu một khoản thu, "
        "hoặc một khoản chi bị ghi thừa."
        if diff > 0
        else (
            f"Thực tế ít hơn app {diff_abs}: có thể thiếu một khoản chi, "
            "hoặc một khoản thu bị ghi thừa."
        )
    )
    sign_note = SIGN_NOTE if check.balance > 0 and result.ledger_balance == -check.balance else ""
    later_match_note = (
        f"Lần đối chiếu ngày {detail.later_match.checked_on:%d/%m/%Y} sau đó đã khớp, "
        "nên có thể bỏ qua lần này."
        if detail.later_match is not None
        else ""
    )
    missing_entry_url = (
        f"{reverse('admin:finance_ledgerentry_add')}?check={check.pk}"
        if not wallet.closed and not detail.entered_after
        else ""
    )
    hints = tuple(
        _entry_row_view(hint.entry, check_id=check.pk, dup_ids=dup_ids, hint_text=_hint_text(hint))
        for hint in detail.hints
    )
    entries_heading = (
        f"Giao dịch từ lần khớp ngày {detail.since.checked_on:%d/%m/%Y} đến {date_text}"
        if detail.since is not None
        else ""
    )
    return _DetailView(
        check_id=check.pk,
        date_text=date_text,
        balance_text=balance_text,
        ledger_balance_text=_money(result.ledger_balance, minor_units=units, code=code),
        summary_text=summary_text,
        sync_note=SYNC_NOTE,
        sign_note=sign_note,
        entered_after_note=ENTERED_AFTER_NOTE if detail.entered_after else "",
        later_match_note=later_match_note,
        closed_note=services.WalletClosed.public_message if wallet.closed else "",
        missing_entry_url=missing_entry_url,
        hints=hints,
        more_hints_note=f"Đang hiện {len(hints)} gợi ý mới nhất." if detail.more_hints else "",
        show_entries_section=True,
        entries_heading=entries_heading,
        opening_balance_text=opening_balance_text,
        more_entries_note=more_entries_note,
        entries=entries,
    )


def _load_checks_page(
    wallet_id: UUID,
    *,
    mode: PrivacyMode,
    check_id: UUID | None = None,
) -> tuple[Wallet, list[CheckResult], CheckDetail | None, set[UUID], int]:
    try:
        with transaction.atomic():
            wallet = selectors.get_wallet(wallet_id, mode=mode)
            all_checks = checks.wallet_checks(wallet.pk, mode=mode)
            target_id = (
                check_id
                if check_id is not None
                else (all_checks[0].check.pk if all_checks else None)
            )
            detail = (
                checks.check_detail(target_id, mode=mode, wallet_id=wallet.pk)
                if target_id is not None
                else None
            )
            dup_ids = (
                duplicates.grouped_ids(mode=mode)
                if detail is not None and (detail.entries or detail.hints)
                else set()
            )
            waiting_count = mails.waiting_by_wallet(mode=mode).get(wallet.pk, 0)
    except vault_reads.EntryNotFound, selectors.WalletCheckNotFound:
        raise Http404 from None
    return wallet, all_checks, detail, dup_ids, waiting_count


def _load_checks_history(
    wallet_id: UUID, *, mode: PrivacyMode
) -> tuple[Wallet, list[CheckResult], int]:
    try:
        with transaction.atomic():
            wallet = selectors.get_wallet(wallet_id, mode=mode)
            all_checks = checks.wallet_checks(wallet.pk, mode=mode)
            waiting_count = mails.waiting_by_wallet(mode=mode).get(wallet.pk, 0)
    except vault_reads.EntryNotFound:
        raise Http404 from None
    return wallet, all_checks, waiting_count


class WalletChecksAdminMixin(_WalletAdminBase):
    """Adds the "Đối chiếu" column, change-page link, and check views to `WalletAdmin`."""

    def get_urls(self) -> list[URLPattern]:
        custom = [
            path(
                "<uuid:wallet_id>/checks/",
                self.admin_site.admin_view(self.wallet_checks_view),
                name="finance_wallet_checks",
            ),
            path(
                "<uuid:wallet_id>/checks/<uuid:check_id>/",
                self.admin_site.admin_view(self.wallet_check_view),
                name="finance_wallet_check",
            ),
        ]
        return [*custom, *super().get_urls()]

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        with transaction.atomic():
            page = super().get_changelist_instance(request)
            rows = list(page.result_list)
            if rows:
                mode = request_mode(request)
                latest = checks.latest_results([row.pk for row in rows], mode=mode)
                waiting = mails.waiting_by_wallet(mode=mode)
                for row in rows:
                    setattr(row, LATEST_CHECK_ATTR, latest.get(row.pk))
                    setattr(row, WAITING_MAILS_ATTR, waiting.get(row.pk, 0))
        return page

    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.method == "GET":
            with transaction.atomic():
                return super().change_view(request, object_id, form_url, extra_context)
        return super().change_view(request, object_id, form_url, extra_context)

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: Any = None,
    ) -> Any:
        if obj is not None and not hasattr(obj, LATEST_CHECK_ATTR):
            latest = checks.latest_results((obj.pk,), mode=request_mode(request))
            setattr(obj, LATEST_CHECK_ATTR, latest.get(obj.pk))
        return super().render_change_form(request, context, add, change, form_url, obj)

    @admin.display(description="thư chờ xem lại")
    def waiting_mails_link(self, obj: Wallet) -> str:
        count: int = getattr(obj, WAITING_MAILS_ATTR, 0)
        if count <= 0:
            return ""
        return format_html(
            '<a href="{}">{} thư của ví này đang chờ xem lại.</a>',
            reverse("admin:finance_ledger_review"),
            count,
        )

    @admin.display(description="đối chiếu")
    def check_link(self, obj: Wallet) -> str:
        result: CheckResult | None = getattr(obj, LATEST_CHECK_ATTR, None)
        if result is None:
            label = "Đối chiếu"
        elif result.state is CheckState.MATCHED:
            label = f"Khớp đến {result.check.checked_on:%d/%m/%Y}"
        else:
            amount = _money(
                abs(result.difference or 0),
                minor_units=obj.currency.minor_units,
                code=obj.currency.code,
            )
            label = f"Lệch {amount} ({result.check.checked_on:%d/%m/%Y})"
        return format_html(
            '<a href="{}">{}</a>',
            reverse("admin:finance_wallet_checks", args=[obj.pk]),
            label,
        )

    def _render_checks_page(
        self,
        request: HttpRequest,
        *,
        wallet: Wallet,
        form: WalletCheckForm,
        all_checks: list[CheckResult],
        detail: CheckDetail | None,
        dup_ids: set[UUID],
        waiting_mail_count: int,
    ) -> TemplateResponse:
        current_id = detail.result.check.pk if detail is not None else None
        context = {
            **self.admin_site.each_context(request),
            "title": "Đối chiếu ví",
            "wallet": wallet,
            "wallet_name": getattr(wallet, vault_reads.PRIMARY_NAME, "") or "—",
            "wallet_balance": _money(
                wallet.balance,
                minor_units=wallet.currency.minor_units,
                code=wallet.currency.code,
            ),
            "waiting_mail_count": waiting_mail_count,
            "review_url": reverse("admin:finance_ledger_review"),
            "wallet_ledger_url": (
                f"{reverse('admin:finance_ledgerentry_changelist')}?wallet={wallet.pk}"
            ),
            "form": form,
            "can_change": self.has_change_permission(request, wallet),
            "detail": (
                _detail_view(detail, wallet=wallet, dup_ids=dup_ids) if detail is not None else None
            ),
            "history": tuple(
                _history_row_view(item, wallet=wallet, current_id=current_id) for item in all_checks
            ),
        }
        return TemplateResponse(request, "finance/wallet_checks.html", context)

    def wallet_checks_view(self, request: HttpRequest, wallet_id: UUID) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            wallet, all_checks, detail, dup_ids, waiting_count = _load_checks_page(
                wallet_id, mode=request_mode(request)
            )
            form = WalletCheckForm(initial={"checked_on": timezone.localdate(vault.clock.now())})
            return self._render_checks_page(
                request,
                wallet=wallet,
                form=form,
                all_checks=all_checks,
                detail=detail,
                dup_ids=dup_ids,
                waiting_mail_count=waiting_count,
            )
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        mode, now = request_mode(request), vault.clock.now()
        form = WalletCheckForm(request.POST)
        if form.is_valid():
            try:
                created = services.create_wallet_check(
                    wallet_id,
                    mode=mode,
                    now=now,
                    balance=form.cleaned_data["balance"],
                    checked_on=form.cleaned_data["checked_on"],
                )
            except (services.InvalidCheckDate, services.CheckBeforeWalletStart) as error:
                form.add_error("checked_on", error.public_message)
            except (services.InvalidWalletAmount, services.FinanceAmountOutOfRange) as error:
                form.add_error("balance", error.public_message)
            except vault_reads.EntryNotFound:
                raise Http404 from None
            else:
                return HttpResponseRedirect(
                    reverse("admin:finance_wallet_check", args=[wallet_id, created.pk])
                )
        wallet, all_checks, waiting_count = _load_checks_history(wallet_id, mode=mode)
        return self._render_checks_page(
            request,
            wallet=wallet,
            form=form,
            all_checks=all_checks,
            detail=None,
            dup_ids=set(),
            waiting_mail_count=waiting_count,
        )

    def wallet_check_view(
        self, request: HttpRequest, wallet_id: UUID, check_id: UUID
    ) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            wallet, all_checks, detail, dup_ids, waiting_count = _load_checks_page(
                wallet_id, mode=request_mode(request), check_id=check_id
            )
            form = WalletCheckForm(initial={"checked_on": timezone.localdate(vault.clock.now())})
            return self._render_checks_page(
                request,
                wallet=wallet,
                form=form,
                all_checks=all_checks,
                detail=detail,
                dup_ids=dup_ids,
                waiting_mail_count=waiting_count,
            )
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        try:
            services.delete_wallet_check(check_id, mode=request_mode(request), wallet_id=wallet_id)
        except selectors.WalletCheckNotFound:
            raise Http404 from None
        messages.success(request, CHECK_DELETED_MESSAGE)
        return HttpResponseRedirect(reverse("admin:finance_wallet_checks", args=[wallet_id]))
