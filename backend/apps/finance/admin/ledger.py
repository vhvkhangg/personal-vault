"""Ledger entry admin form and registration; the service layer owns every write."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.options import IS_POPUP_VAR
from django.contrib.admin.utils import flatten_fieldsets
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.urls import reverse
from django.utils import timezone

from apps.finance import (
    checks,
    displays,
    mails,
    periods,
    recurring,
    selectors,
    services,
)
from apps.finance.admin.budgets import LedgerBudgetsAdminMixin
from apps.finance.admin.categories import CategoryChoiceField
from apps.finance.admin.duplicates import LedgerDuplicatesAdminMixin, parse_query_uuid
from apps.finance.admin.helpers import notify_entry_budgets, single_value
from apps.finance.admin.mail_box import LedgerMailBoxAdminMixin
from apps.finance.admin.mails import LedgerMailsAdminMixin
from apps.finance.admin.report import LedgerReportAdminMixin
from apps.finance.admin.review import LedgerReviewAdminMixin
from apps.finance.admin.wallets import currency_label
from apps.finance.displays import category_path, ledger_rate
from apps.finance.models import (
    Category,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    Recurring,
    Wallet,
    WalletCheck,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import DateBox, StaleDeleteMixin, StaleFormMixin
from shared.money import AmountOutOfRange, InvalidAmount, format_amount, parse_amount
from shared.privacy import PrivacyMode, request_mode

CHECK_DIFFERENCE_FIELD = "pv_difference"
PREFILLED_AMOUNT_FIELD = "pv_prefilled"
REPEAT_ID_FIELD = "pv_repeat"
REPEAT_DUE_FIELD = "pv_due"
REPEAT_STATE_FIELD = "pv_repeat_state"
_REPEAT_FIELDS = (REPEAT_ID_FIELD, REPEAT_DUE_FIELD, REPEAT_STATE_FIELD)
MAIL_ID_FIELD = "pv_mail"
MAIL_STATE_FIELD = "pv_mail_state"
_MAIL_FIELDS = (MAIL_ID_FIELD, MAIL_STATE_FIELD)
_CHECK_DETAIL_CACHE_ATTR = "_pv_ledger_check_detail"
_REVIEW_ADD_ATTR = "_pv_ledger_review_add"
_REVIEW_RECORDED_ATTR = "_pv_ledger_review_recorded"
CHECK_ALREADY_MATCHED_MESSAGE = (
    "Lần đối chiếu này đã khớp nên chưa ghi gì: có thể khoản này vừa được ghi hoặc đồng bộ về. "
    "Vẫn muốn ghi thì vào Giao dịch → Thêm."
)
CHECK_DIFFERENCE_CHANGED_MESSAGE = (
    "Số lệch đã thay đổi sau khi trang này mở ra nên chưa ghi gì: "
    "có thể khoản này vừa được ghi hoặc đồng bộ về. "
    "Mở lại lần đối chiếu để xem số lệch mới."
)
CHECK_DELETED_MESSAGE = (
    "Lần đối chiếu này đã bị xóa sau khi trang này mở ra nên chưa ghi gì. "
    "Vẫn muốn ghi thì vào Giao dịch → Thêm."
)
LEDGER_DATE_REQUIRED = "Cần ngày giao dịch."
LEDGER_ADD_DATE_HELP = "Ví dụ: 29/12/2026. Để trống: hôm nay. Không sau hôm nay."

if TYPE_CHECKING:
    LedgerFormBase = forms.ModelForm[LedgerEntry]
    LedgerAdminBase = admin.ModelAdmin[LedgerEntry]
    LedgerWalletFieldBase = forms.ModelChoiceField[Wallet]
else:
    LedgerFormBase = forms.ModelForm
    LedgerAdminBase = admin.ModelAdmin
    LedgerWalletFieldBase = forms.ModelChoiceField


class LedgerWalletChoice(LedgerWalletFieldBase):
    def label_from_instance(self, obj: Wallet) -> str:
        return f"{getattr(obj, vault_reads.PRIMARY_NAME, '') or ''} · {obj.currency.code}"


class LedgerCategoryChoice(CategoryChoiceField):
    def label_from_instance(self, obj: Category) -> str:
        return f"{obj.get_flow_display()} · {category_path(obj)}"


class LedgerForm(LedgerFormBase):
    flow = forms.ChoiceField(label="Loại", choices=LedgerFlow.choices)
    wallet = LedgerWalletChoice(queryset=None, label="Ví")
    amount = forms.CharField(
        label="Số tiền", widget=forms.TextInput(attrs={"inputmode": "decimal"}),
        help_text=(
            "Ví dụ: 45000 (VND), 12.34 (USD). Luôn là số dương: Loại cho biết tiền vào hay ra. "
            "Không dùng dấu ngăn hàng nghìn."
        ),
        error_messages={"required": services.InvalidLedgerAmount.public_message},
    )  # fmt: skip
    category = LedgerCategoryChoice(
        queryset=None,
        required=False,
        label="Danh mục",
        help_text="Không biết chọn gì thì chọn Khác.",
    )
    to_wallet = LedgerWalletChoice(queryset=None, required=False, label="Đến ví")
    to_amount = forms.CharField(
        label="Số tiền nhận", required=False,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
        help_text=(
            "Chỉ khi hai ví khác tiền tệ, ví dụ 2540000 khi đổi 100 USD sang ví VND. "
            "Cùng tiền tệ thì để trống."
        ),
    )  # fmt: skip
    occurred_on = forms.DateField(
        label="Ngày", required=False, widget=DateBox, help_text=LEDGER_ADD_DATE_HELP,
        error_messages={"required": LEDGER_DATE_REQUIRED},
    )  # fmt: skip
    note = forms.CharField(
        label="Ghi chú", required=False, help_text="Ví dụ: Cà phê với bạn. Tối đa 200 ký tự.",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )  # fmt: skip

    class Meta:
        model = LedgerEntry
        fields = list(services.LEDGER_FIELDS)

    class Media:
        js = ("finance/ledger-form.js",)

    def __init__(self, *args: Any, mode: PrivacyMode, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.mode = mode
        self.now = vault.clock.now()
        wallets = selectors.ordered_wallet_admin_rows(mode=mode)
        choices = wallets.filter(closed=False)
        if self.instance._state.adding:
            self.initial.setdefault("flow", LedgerFlow.EXPENSE)
            open_ids = list(choices.values_list("pk", flat=True)[:2])
            if len(open_ids) == 1:
                self.initial.setdefault("wallet", open_ids[0])
            elif not open_ids:
                self.fields[
                    "wallet"
                ].help_text = "Chưa có ví đang dùng: thêm ví ở Tài chính → Ví trước."
        else:
            entry = self.instance
            choices = wallets.filter(
                Q(closed=False) | Q(pk__in=[entry.wallet_id, entry.to_wallet_id])
            )
            self.fields["occurred_on"].required = True
            self.fields["occurred_on"].help_text = "Ví dụ: 29/12/2026. Không sau hôm nay."
            self.initial["amount"] = format_amount(
                entry.amount, minor_units=entry.wallet.currency.minor_units
            )
            to_wallet = entry.to_wallet
            self.initial["to_amount"] = (
                format_amount(entry.to_amount, minor_units=to_wallet.currency.minor_units)
                if to_wallet is not None
                and to_wallet.currency_id != entry.wallet.currency_id
                and entry.to_amount is not None
                else ""
            )
        offered_wallets = list(choices)
        for key in ("wallet", "to_wallet"):
            field = cast(LedgerWalletChoice, self.fields[key])
            # Validate against live wallets so the service can explain a closed choice.
            field.queryset = wallets
            field.widget.choices = [
                ("", field.empty_label),
                *((wallet.pk, field.label_from_instance(wallet)) for wallet in offered_wallets),
            ]
        categories = selectors.ledger_category_options()
        cast(LedgerCategoryChoice, self.fields["category"]).queryset = categories

    def values(self) -> dict[str, Any]:
        data = self.cleaned_data
        values = {key: data[key] for key in services.LEDGER_FIELDS}
        for key in ("wallet", "to_wallet", "category"):
            values[key] = data[key].pk if data[key] is not None else None
        values["to_amount"] = data["to_amount"] or None
        if self.instance._state.adding:
            return values
        if "not_duplicate" in data:
            values["not_duplicate"] = data["not_duplicate"]
        if "remember" in data:
            values["remember"] = data["remember"]
        changes = {key: value for key, value in values.items() if key in self.changed_data}
        if "wallet" in changes:
            changes["amount"] = values["amount"]
        if "to_wallet" in changes and values["to_amount"] is not None:
            changes["to_amount"] = values["to_amount"]
        if "flow" in changes and values["to_amount"] is None:
            changes["to_amount"] = None
        return changes

    def _post_clean(self) -> None:
        # The form carries decimal text, so validate through the service before saving minor units.
        if self.errors:
            return
        entry_id = None if self.instance._state.adding else self.instance.pk
        try:
            services.check_ledger_entry(
                mode=self.mode, now=self.now, values=self.values(), entry_id=entry_id
            )
        except vault_reads.VaultError as error:
            self.add_error(None, error.public_message)


class LedgerWalletFilter(admin.SimpleListFilter):
    title = "ví"
    parameter_name = "wallet"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> list[tuple[str, str]]:
        rows = selectors.ordered_wallet_admin_rows(mode=request_mode(request))
        return [
            (str(wallet.pk), getattr(wallet, vault_reads.PRIMARY_NAME, "") or "") for wallet in rows
        ]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[LedgerEntry]
    ) -> QuerySet[LedgerEntry]:
        selected = self.value()
        if selected is None:
            return queryset
        try:
            return selectors.filter_ledger_wallet(queryset, UUID(selected))
        except ValueError:
            return queryset.none()


class LedgerCurrencyFilter(admin.SimpleListFilter):
    title = "tiền tệ"
    parameter_name = "currency"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> list[tuple[str, str]]:
        return [
            (currency.code, currency_label(currency))
            for currency in selectors.wallet_currencies(mode=request_mode(request))
        ]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[LedgerEntry]
    ) -> QuerySet[LedgerEntry]:
        selected = self.value()
        if selected is None:
            return queryset
        return selectors.filter_ledger_currency(queryset, selected)


class LedgerCategoryFilter(admin.SimpleListFilter):
    title = "danh mục"
    parameter_name = "category"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> list[tuple[str, str]]:
        categories = selectors.ledger_category_options()
        return [
            (str(category.pk), f"{category.get_flow_display()} · {category_path(category)}")
            for category in categories
        ]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[LedgerEntry]
    ) -> QuerySet[LedgerEntry]:
        selected = self.value()
        if selected is None:
            return queryset
        try:
            return selectors.filter_ledger_category(queryset, UUID(selected))
        except ValueError:
            return queryset.none()


class LedgerPeriodFilter(admin.SimpleListFilter):
    title = "khoảng ngày"
    parameter_name = "period"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> list[tuple[str, str]]:
        raw = self.value()
        if raw is None:
            return []
        parsed = periods.parse_date_range(raw)
        label = periods.display_range(*parsed) if parsed is not None else "không đọc được"
        return [(raw, label)]

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[LedgerEntry]
    ) -> QuerySet[LedgerEntry]:
        raw = self.value()
        if raw is None:
            return queryset
        parsed = periods.parse_date_range(raw)
        if parsed is None:
            return queryset.none()
        first, last = parsed
        return selectors.filter_ledger_period(queryset, first, last)


class LedgerSourceFilter(admin.SimpleListFilter):
    title = "nguồn"
    parameter_name = "source"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> list[tuple[str, str]]:
        return list(LedgerSource.choices)

    def queryset(
        self, request: HttpRequest, queryset: QuerySet[LedgerEntry]
    ) -> QuerySet[LedgerEntry]:
        selected = self.value()
        if selected is None:
            return queryset
        return selectors.filter_ledger_source(queryset, selected)


@dataclass(frozen=True, slots=True)
class _PrefilledAmount:
    """Amount text and currency filled in by the app on a prefilled add form."""

    amount_text: str = field(repr=False)
    currency_code: str
    is_mail_own: bool


@dataclass(frozen=True, slots=True)
class _ReviewAddContext:
    """Validated context for 'Sửa rồi ghi' of either a repeat turn or a waiting bank mail."""

    token: str
    repeat: Recurring | None = None
    due_on: date | None = None
    mail_row: mails.WaitingMailRow | None = None


def _prefilled_amount(
    ctx: _ReviewAddContext | None, detail: checks.CheckDetail | None = None
) -> _PrefilledAmount | None:
    """Return the exact figure and currency filled into the form's amount box, if any."""
    if ctx is not None and ctx.repeat is not None:
        repeat = ctx.repeat
        if not repeat.wallet.closed and repeat.amount is not None:
            return _PrefilledAmount(
                amount_text=format_amount(
                    repeat.amount, minor_units=repeat.wallet.currency.minor_units
                ),
                currency_code=repeat.wallet.currency.code,
                is_mail_own=False,
            )
        return None
    if ctx is not None and ctx.mail_row is not None:
        row = ctx.mail_row
        if row.wallet is not None and not row.wallet.closed:
            if row.amount is not None:
                return _PrefilledAmount(
                    amount_text=format_amount(
                        row.amount, minor_units=row.wallet.currency.minor_units
                    ),
                    currency_code=row.wallet.currency.code,
                    is_mail_own=False,
                )
            return None
        if row.mail.amount_text and row.mail.currency_code:
            return _PrefilledAmount(
                amount_text=row.mail.amount_text,
                currency_code=row.mail.currency_code,
                is_mail_own=True,
            )
        return None
    if (
        ctx is None
        and detail is not None
        and detail.result.state is checks.CheckState.OFF
        and not detail.result.check.wallet.closed
        and detail.result.difference is not None
        and not detail.entered_after
    ):
        wallet = detail.result.check.wallet
        return _PrefilledAmount(
            amount_text=format_amount(
                abs(detail.result.difference), minor_units=wallet.currency.minor_units
            ),
            currency_code=wallet.currency.code,
            is_mail_own=False,
        )
    return None


def _parse_prefilled_amount(
    data: Mapping[str, Any], key: str, *, minor_units: Mapping[str, int]
) -> tuple[str, str] | None:
    """Parse a posted `pv_prefilled` token ('315000 VND'); missing or odd values give None."""
    raw = single_value(data, key) if isinstance(data, QueryDict) else data.get(key)
    if not isinstance(raw, str):
        return None
    parts = raw.strip().split()
    if len(parts) != 2:
        return None
    amount_text, currency_code = parts
    units = minor_units.get(currency_code)
    if units is None:
        return None
    try:
        parsed = parse_amount(amount_text, minor_units=units)
    except InvalidAmount, AmountOutOfRange:
        return None
    if parsed <= 0:
        return None
    return amount_text, currency_code


def _parse_repeat_triple(
    mapping: QueryDict, *, keys: tuple[str, str, str]
) -> tuple[UUID, date, str] | None:
    raw_id = single_value(mapping, keys[0])
    raw_due = single_value(mapping, keys[1])
    raw_state = single_value(mapping, keys[2])
    if not raw_id or not raw_due or not raw_state or len(raw_due) != 10:
        return None
    try:
        return UUID(raw_id), date.fromisoformat(raw_due), raw_state
    except ValueError:
        return None


def _parse_mail_pair(mapping: QueryDict, *, keys: tuple[str, str]) -> tuple[UUID, str] | None:
    raw_id = single_value(mapping, keys[0])
    raw_state = single_value(mapping, keys[1])
    if not raw_id or not raw_state:
        return None
    try:
        return UUID(raw_id), raw_state
    except ValueError:
        return None


def _mail_can_remember(entry: LedgerEntry) -> bool:
    return entry.mail is not None and mails.can_teach(entry.mail)


@admin.register(LedgerEntry)
class LedgerEntryAdmin(
    LedgerMailBoxAdminMixin,
    LedgerMailsAdminMixin,
    LedgerReviewAdminMixin,
    LedgerBudgetsAdminMixin,
    LedgerReportAdminMixin,
    LedgerDuplicatesAdminMixin,
    StaleDeleteMixin,
    StaleFormMixin,
    LedgerAdminBase,
):
    change_list_template = "finance/ledger_change_list.html"
    form = LedgerForm
    list_display = ["occurred_on", "flow", "wallet_text", "category_text", "amount_text", "note"]
    list_filter = [
        "flow",
        LedgerSourceFilter,
        LedgerWalletFilter,
        LedgerCurrencyFilter,
        LedgerCategoryFilter,
        LedgerPeriodFilter,
    ]
    date_hierarchy = "occurred_on"
    show_facets = admin.ShowFacets.NEVER

    def get_queryset(self, request: HttpRequest) -> QuerySet[LedgerEntry]:
        mode = request_mode(request)
        return selectors.with_ledger_wallet_names(
            selectors.list_ledger_entries(mode=mode), mode=mode
        )

    def get_fields(self, request: HttpRequest, obj: LedgerEntry | None = None) -> tuple[str, ...]:
        extra: list[str] = []
        if obj is not None and obj.not_duplicate:
            extra.append("not_duplicate")
        if obj is not None and _mail_can_remember(obj):
            extra.append("remember")
        return (*services.LEDGER_FIELDS, *extra, *self.get_readonly_fields(request, obj))

    def get_readonly_fields(
        self, request: HttpRequest, obj: LedgerEntry | None = None
    ) -> tuple[str, ...]:
        fields: list[str] = []
        if obj is not None and ledger_rate(obj):
            fields.append("rate_text")
        if obj is not None and obj.mail is not None:
            fields.append("mail_source_text")
        return tuple(fields)

    def _permitted_check_id(self, request: HttpRequest) -> UUID | None:
        if not (
            request.user.has_perm("finance.view_wallet")
            or request.user.has_perm("finance.change_wallet")
        ):
            return None
        return parse_query_uuid(request, "check")

    def _valid_check(self, request: HttpRequest) -> WalletCheck | None:
        check_id = self._permitted_check_id(request)
        if check_id is None:
            return None
        try:
            return selectors.get_wallet_check(check_id, mode=request_mode(request))
        except selectors.WalletCheckNotFound:
            return None

    def _read_check_detail(self, request: HttpRequest) -> checks.CheckDetail | None:
        check_id = self._permitted_check_id(request)
        if check_id is None:
            return None
        try:
            return checks.check_detail(check_id, mode=request_mode(request))
        except selectors.WalletCheckNotFound:
            return None

    def _check_detail(self, request: HttpRequest) -> checks.CheckDetail | None:
        if not hasattr(request, _CHECK_DETAIL_CACHE_ATTR):
            setattr(request, _CHECK_DETAIL_CACHE_ATTR, self._read_check_detail(request))
        return cast(checks.CheckDetail | None, getattr(request, _CHECK_DETAIL_CACHE_ATTR))

    def _check_return_url(self, request: HttpRequest) -> str | None:
        check = self._valid_check(request)
        if check is None:
            return None
        return reverse("admin:finance_wallet_check", args=[check.wallet_id, check.pk])

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: Any = None,
    ) -> Any:
        if change:
            check = self._valid_check(request)
            if check is not None:
                preserved = list(context.get("preserved_qsl") or ())
                preserved.append(("check", str(check.pk)))
                context["preserved_qsl"] = preserved
        return super().render_change_form(request, context, add, change, form_url, obj)

    def _is_review_add_request(self, request: HttpRequest) -> bool:
        if any(key in request.GET for key in ("repeat", "due", "mail", "state")):
            return True
        return request.method == "POST" and any(
            key in request.POST for key in (*_REPEAT_FIELDS, *_MAIL_FIELDS)
        )

    def _review_add_context(self, request: HttpRequest) -> _ReviewAddContext | None:
        return cast(_ReviewAddContext | None, getattr(request, _REVIEW_ADD_ATTR, None))

    def _resolve_review_add(
        self, request: HttpRequest, *, mode: PrivacyMode, today: date
    ) -> _ReviewAddContext | None:
        get_repeat = any(key in request.GET for key in ("repeat", "due"))
        get_mail = "mail" in request.GET
        if request.method == "POST":
            mapping = request.POST
            repeat_keys, mail_keys = _REPEAT_FIELDS, _MAIL_FIELDS
            has_repeat = any(key in mapping for key in repeat_keys)
            has_mail = any(key in mapping for key in mail_keys)
            if has_repeat == has_mail or (has_repeat and get_mail) or (has_mail and get_repeat):
                return None
        else:
            mapping = request.GET
            repeat_keys, mail_keys = ("repeat", "due", "state"), ("mail", "state")
            has_repeat, has_mail = get_repeat, get_mail
            if has_repeat == has_mail:
                return None

        if has_repeat:
            parsed_repeat = _parse_repeat_triple(mapping, keys=repeat_keys)
            if parsed_repeat is None:
                return None
            repeat_id, due_on, token = parsed_repeat
            repeat_row = recurring.review_row_for(repeat_id, due_on, mode=mode, today=today)
            if repeat_row is None or repeat_row.state != token:
                return None
            return _ReviewAddContext(token=token, repeat=repeat_row.recurring, due_on=due_on)

        parsed_mail = _parse_mail_pair(mapping, keys=mail_keys)
        if parsed_mail is None:
            return None
        mail_id, token = parsed_mail
        mail_row = mails.waiting_row_for(mail_id, mode=mode)
        if mail_row is None or mail_row.state != token:
            return None
        return _ReviewAddContext(token=token, mail_row=mail_row)

    def add_view(
        self,
        request: HttpRequest,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if not self._is_review_add_request(request):
            return super().add_view(request, form_url, extra_context)
        if not self.has_add_permission(request):
            raise PermissionDenied
        refused = self.keep_page_mode(request)
        if refused is not None:
            return refused
        mode = request_mode(request)
        today = timezone.localdate(vault.clock.now())
        review_url = reverse("admin:finance_ledger_review")
        with transaction.atomic():
            ctx = self._resolve_review_add(request, mode=mode, today=today)
            if ctx is None:
                messages.warning(request, services.TurnChangedMeanwhile.public_message)
                return HttpResponseRedirect(review_url)
            setattr(request, _REVIEW_ADD_ATTR, ctx)
            try:
                return super().add_view(request, form_url, extra_context)
            except (services.TurnChangedMeanwhile, services.MailChangedMeanwhile) as error:
                messages.warning(request, error.public_message)
                return HttpResponseRedirect(review_url)

    def get_changeform_initial_data(self, request: HttpRequest) -> dict[str, Any]:
        initial: dict[str, Any] = super().get_changeform_initial_data(request)
        for key in ("check", "repeat", "due", "mail", "state"):
            initial.pop(key, None)
        review_ctx = self._review_add_context(request)
        if review_ctx is not None:
            prefilled = _prefilled_amount(review_ctx)
            if review_ctx.repeat is not None and review_ctx.due_on is not None:
                repeat = review_ctx.repeat
                initial["flow"] = repeat.flow
                initial["wallet"] = "" if repeat.wallet.closed else str(repeat.wallet_id)
                if prefilled is not None:
                    initial["amount"] = prefilled.amount_text
                if repeat.to_wallet is not None:
                    initial["to_wallet"] = (
                        "" if repeat.to_wallet.closed else str(repeat.to_wallet_id)
                    )
                if repeat.category_id is not None:
                    initial["category"] = str(repeat.category_id)
                initial["occurred_on"] = review_ctx.due_on
                initial["note"] = repeat.name
                return initial
            if review_ctx.mail_row is not None:
                row = review_ctx.mail_row
                initial["flow"] = row.target.flow if row.target is not None else LedgerFlow.EXPENSE
                initial["wallet"] = (
                    str(row.wallet.pk) if row.wallet is not None and not row.wallet.closed else ""
                )
                if prefilled is not None:
                    initial["amount"] = prefilled.amount_text
                if row.target is not None and row.target.category_id is not None:
                    initial["category"] = str(row.target.category_id)
                if row.target is not None and row.target.to_wallet_id is not None:
                    initial["to_wallet"] = str(row.target.to_wallet_id)
                initial["occurred_on"] = row.day
                initial["note"] = row.note
                return initial
        detail = self._check_detail(request)
        if detail is None or detail.result.state is not checks.CheckState.OFF:
            return initial
        check = detail.result.check
        wallet = check.wallet
        if wallet.closed:
            return initial
        initial["wallet"] = str(wallet.pk)
        initial["occurred_on"] = check.checked_on
        diff = detail.result.difference
        if diff is not None:
            initial["flow"] = LedgerFlow.INCOME if diff > 0 else LedgerFlow.EXPENSE
            prefilled_check = _prefilled_amount(None, detail)
            if prefilled_check is not None:
                initial["amount"] = prefilled_check.amount_text
        return initial

    def _uses_difference_field(self, request: HttpRequest) -> bool:
        if self._review_add_context(request) is not None:
            return False
        detail = self._check_detail(request)
        return (detail is not None and detail.result.state is checks.CheckState.OFF) or (
            request.method == "POST" and CHECK_DIFFERENCE_FIELD in request.POST
        )

    def get_fieldsets(self, request: HttpRequest, obj: Any = None) -> Any:
        fieldsets = list(super().get_fieldsets(request, obj))
        review_ctx = self._review_add_context(request) if obj is None else None
        if review_ctx is not None:
            name, options = fieldsets[-1]
            if review_ctx.repeat is not None:
                added: tuple[str, ...] = (*_REPEAT_FIELDS, PREFILLED_AMOUNT_FIELD)
            elif review_ctx.mail_row is not None and mails.can_teach(review_ctx.mail_row.mail):
                added = ("remember", *_MAIL_FIELDS, PREFILLED_AMOUNT_FIELD)
            else:
                added = (*_MAIL_FIELDS, PREFILLED_AMOUNT_FIELD)
            fieldsets[-1] = (name, {**options, "fields": (*options["fields"], *added)})
            return fieldsets
        if obj is None and self._uses_difference_field(request):
            name, options = fieldsets[-1]
            fieldsets[-1] = (
                name,
                {
                    **options,
                    "fields": (*options["fields"], CHECK_DIFFERENCE_FIELD, PREFILLED_AMOUNT_FIELD),
                },
            )
        return fieldsets

    def get_form(
        self,
        request: HttpRequest,
        obj: LedgerEntry | None = None,
        change: bool = False,
        **kwargs: Any,
    ) -> type[LedgerForm]:
        fields = (
            kwargs["fields"]
            if "fields" in kwargs
            else flatten_fieldsets(self.get_fieldsets(request, obj))
        )
        excluded = {
            CHECK_DIFFERENCE_FIELD,
            PREFILLED_AMOUNT_FIELD,
            *_REPEAT_FIELDS,
            *_MAIL_FIELDS,
        }
        if not change:
            excluded.add("remember")
        if fields is not None and excluded & set(fields):
            kwargs["fields"] = [name for name in fields if name not in excluded]
        form_class = cast(type[LedgerForm], super().get_form(request, obj, change, **kwargs))
        mode = request_mode(request)
        review_ctx = None if change else self._review_add_context(request)
        detail = None if (change or review_ctx is not None) else self._check_detail(request)
        has_difference_field = (
            False if (change or review_ctx is not None) else self._uses_difference_field(request)
        )
        has_prefilled_field = review_ctx is not None or has_difference_field
        initial_prefilled = _prefilled_amount(review_ctx, detail) if has_prefilled_field else None
        prefilled_token = (
            f"{initial_prefilled.amount_text} {initial_prefilled.currency_code}"
            if initial_prefilled is not None and not initial_prefilled.is_mail_own
            else ""
        )
        expected_difference = (
            str(detail.result.difference)
            if detail is not None
            and detail.result.state is checks.CheckState.OFF
            and detail.result.difference is not None
            else None
        )
        remember_help = LedgerEntry._meta.get_field("remember").help_text

        class RequestLedgerForm(form_class):  # type: ignore[valid-type, misc]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, mode=mode, **kwargs)
                if review_ctx is not None:
                    if review_ctx.repeat is not None and review_ctx.due_on is not None:
                        self.fields[REPEAT_ID_FIELD] = forms.CharField(
                            required=False,
                            widget=forms.HiddenInput,
                            initial=str(review_ctx.repeat.pk),
                        )
                        self.fields[REPEAT_DUE_FIELD] = forms.CharField(
                            required=False,
                            widget=forms.HiddenInput,
                            initial=review_ctx.due_on.isoformat(),
                        )
                        self.fields[REPEAT_STATE_FIELD] = forms.CharField(
                            required=False,
                            widget=forms.HiddenInput,
                            initial=review_ctx.token,
                        )
                    elif review_ctx.mail_row is not None:
                        mail = review_ctx.mail_row.mail
                        if mail.amount_text:
                            minor_units = {
                                c.code: c.minor_units for c in selectors.currency_options(mode=mode)
                            }
                            shown = displays.mail_amount_display(
                                mail.amount_text, mail.currency_code, minor_units=minor_units
                            )
                            if shown:
                                self.fields[
                                    "amount"
                                ].help_text = f"Thư ghi {shown}. {self.fields['amount'].help_text}"
                        if mails.can_teach(mail):
                            self.fields["remember"] = forms.BooleanField(
                                required=False,
                                label="Lần sau tự ghi",
                                help_text=remember_help,
                                initial=review_ctx.mail_row.remember,
                            )
                        self.fields[MAIL_ID_FIELD] = forms.CharField(
                            required=False,
                            widget=forms.HiddenInput,
                            initial=str(mail.pk),
                        )
                        self.fields[MAIL_STATE_FIELD] = forms.CharField(
                            required=False,
                            widget=forms.HiddenInput,
                            initial=review_ctx.token,
                        )
                if has_difference_field:
                    self.fields[CHECK_DIFFERENCE_FIELD] = forms.CharField(
                        required=False, widget=forms.HiddenInput, initial=expected_difference or ""
                    )
                if has_prefilled_field:
                    self.fields[PREFILLED_AMOUNT_FIELD] = forms.CharField(
                        required=False, widget=forms.HiddenInput, initial=prefilled_token
                    )

            def clean(self) -> dict[str, Any]:
                data: dict[str, Any] = super().clean() or {}
                if has_prefilled_field:
                    wallet_obj = data.get("wallet")
                    raw_amount = data.get("amount")
                    if wallet_obj is not None and isinstance(raw_amount, str):
                        minor_units = {
                            c.code: c.minor_units for c in selectors.currency_options(mode=mode)
                        }
                        posted_prefilled = _parse_prefilled_amount(
                            self.data,
                            self.add_prefix(PREFILLED_AMOUNT_FIELD),
                            minor_units=minor_units,
                        )
                        if (
                            posted_prefilled is not None
                            and wallet_obj.currency.code != posted_prefilled[1]
                            and raw_amount.strip() == posted_prefilled[0]
                        ):
                            shown = displays.mail_amount_display(
                                posted_prefilled[0],
                                posted_prefilled[1],
                                minor_units=minor_units,
                            )
                            self.add_error(
                                "amount",
                                f"App điền {shown}, còn ví này dùng {wallet_obj.currency.code}: "
                                "nhập số tiền của ví này.",
                            )
                        elif review_ctx is not None and review_ctx.mail_row is not None:
                            try:
                                services.check_mail_amount(
                                    review_ctx.mail_row.mail,
                                    wallet=wallet_obj,
                                    amount=raw_amount,
                                    mode=mode,
                                )
                            except services.MailForeignAmountUnchanged as error:
                                self.add_error("amount", error.public_message)
                if detail is None:
                    if has_difference_field:
                        self.add_error(None, CHECK_DELETED_MESSAGE)
                    return data
                if detail.result.state is checks.CheckState.BEFORE_START:
                    return data
                if detail.result.state is checks.CheckState.MATCHED:
                    self.add_error(None, CHECK_ALREADY_MATCHED_MESSAGE)
                    return data
                posted = self.data.get(self.add_prefix(CHECK_DIFFERENCE_FIELD))
                if posted != expected_difference:
                    self.add_error(None, CHECK_DIFFERENCE_CHANGED_MESSAGE)
                return data

        return cast(type[LedgerForm], RequestLedgerForm)

    @admin.display(description="ví")
    def wallet_text(self, obj: LedgerEntry) -> str:
        return displays.wallet_text(obj)

    @admin.display(description="danh mục")
    def category_text(self, obj: LedgerEntry) -> str:
        return displays.category_text(obj)

    @admin.display(description="số tiền")
    def amount_text(self, obj: LedgerEntry) -> str:
        return displays.amount_text(obj)

    def record_name(self, obj: LedgerEntry) -> str:
        parts = (f"{obj.occurred_on:%d/%m/%Y}", self.category_text(obj), self.amount_text(obj))
        return " · ".join(part for part in parts if part)

    @admin.display(description="tỷ giá")
    def rate_text(self, obj: LedgerEntry) -> str:
        return ledger_rate(obj)

    @admin.display(description="nguồn")
    def mail_source_text(self, obj: LedgerEntry) -> str:
        return displays.bank_mail_source_text(obj.mail) if obj.mail is not None else ""

    def save_model(
        self, request: HttpRequest, obj: LedgerEntry, form: LedgerForm, change: bool
    ) -> None:
        mode, values = request_mode(request), form.values()
        review_ctx = None if change else self._review_add_context(request)
        if review_ctx is not None:
            if review_ctx.repeat is not None and review_ctx.due_on is not None:
                turn = services.record_turn(
                    review_ctx.repeat.pk,
                    review_ctx.due_on,
                    mode=mode,
                    now=form.now,
                    values=values,
                    expected_state=review_ctx.token,
                )
                if turn.entry is not None:
                    obj.pk = turn.entry.pk
                setattr(
                    request,
                    _REVIEW_RECORDED_ATTR,
                    f"Đã ghi “{review_ctx.repeat.name}” ngày {review_ctx.due_on:%d/%m/%Y}.",
                )
                return
            if review_ctx.mail_row is not None:
                saved_mail_entry = services.enter_mail(
                    review_ctx.mail_row.mail.pk,
                    mode=mode,
                    now=form.now,
                    values=values,
                    remember=bool(form.cleaned_data.get("remember", False)),
                    expected_state=review_ctx.token,
                )
                obj.pk = saved_mail_entry.pk
                setattr(request, _REVIEW_RECORDED_ATTR, "Đã ghi 1 khoản.")
                return
        if change:
            saved = services.update_ledger_entry(obj.pk, mode=mode, now=form.now, changes=values)
        else:
            saved = services.create_ledger_entry(
                mode=mode, now=form.now, flow=values["flow"], wallet_id=values["wallet"],
                amount=values["amount"], category_id=values["category"],
                to_wallet_id=values["to_wallet"], to_amount=values["to_amount"],
                occurred_on=values["occurred_on"], note=values["note"],
            )  # fmt: skip
        obj.pk = saved.pk

    def _describe(self, entry: LedgerEntry) -> str:
        parts = (
            entry.occurred_on.strftime("%d/%m/%Y"),
            entry.get_flow_display(),
            self.wallet_text(entry),
            self.category_text(entry),
            self.amount_text(entry),
            entry.note,
        )
        return " · ".join(part for part in parts if part)

    def get_deleted_objects(
        self, objs: Iterable[LedgerEntry], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        entries = list(objs)
        protected: list[str] = []
        for entry in entries:
            try:
                services.check_ledger_delete(entry)
            except services.WalletClosed as error:
                protected.append(error.public_message)
                break
        return [self._describe(entry) for entry in entries], {}, set(), protected

    def stale_delete_query(self, request: HttpRequest) -> str:
        check = self._valid_check(request)
        return urlencode({"check": str(check.pk)}) if check is not None else ""

    def _clean_addanother_redirect(
        self, request: HttpRequest, response: HttpResponse
    ) -> HttpResponse:
        if (
            "_addanother" not in request.POST
            or IS_POPUP_VAR in request.POST
            or not isinstance(response, HttpResponseRedirect)
            or "check" not in request.GET
        ):
            return response
        detail = self._read_check_detail(request)
        if detail is not None and detail.result.state is checks.CheckState.OFF:
            return response
        parts = urlsplit(response["Location"])
        kept = [(k, v) for k, v in parse_qsl(parts.query) if k != "check"]
        return HttpResponseRedirect(urlunsplit(parts._replace(query=urlencode(kept))))

    def _notify_budgets(self, request: HttpRequest, obj: LedgerEntry) -> None:
        if IS_POPUP_VAR in request.POST:
            return
        notify_entry_budgets(request, obj.pk)

    def response_add(
        self, request: HttpRequest, obj: LedgerEntry, post_url_continue: str | None = None
    ) -> HttpResponse:
        recorded_message = cast(str | None, getattr(request, _REVIEW_RECORDED_ATTR, None))
        if recorded_message is not None and IS_POPUP_VAR not in request.POST:
            messages.success(request, recorded_message)
            self._notify_budgets(request, obj)
            return HttpResponseRedirect(reverse("admin:finance_ledger_review"))
        response = self._clean_addanother_redirect(
            request, super().response_add(request, obj, post_url_continue)
        )
        self._notify_budgets(request, obj)
        return response

    def response_change(self, request: HttpRequest, obj: LedgerEntry) -> HttpResponse:
        response = self._clean_addanother_redirect(request, super().response_change(request, obj))
        self._notify_budgets(request, obj)
        return response

    def response_post_save_add(
        self, request: HttpRequest, obj: LedgerEntry
    ) -> HttpResponseRedirect:
        url = self._check_return_url(request)
        if url is not None:
            return HttpResponseRedirect(url)
        return super().response_post_save_add(request, obj)

    def response_post_save_change(
        self, request: HttpRequest, obj: LedgerEntry
    ) -> HttpResponseRedirect:
        url = self._check_return_url(request)
        if url is not None:
            return HttpResponseRedirect(url)
        return super().response_post_save_change(request, obj)

    def response_delete(self, request: HttpRequest, obj_display: str, obj_id: Any) -> HttpResponse:
        response = super().response_delete(request, obj_display, obj_id)
        if IS_POPUP_VAR not in request.POST:
            if request.GET.get("from") == "duplicates" and self.has_view_or_change_permission(
                request
            ):
                return HttpResponseRedirect(reverse("admin:finance_ledger_duplicates"))
            url = self._check_return_url(request)
            if url is not None:
                return HttpResponseRedirect(url)
        return response

    def delete_model(self, request: HttpRequest, obj: LedgerEntry) -> None:
        services.delete_ledger_entry(obj.pk, mode=request_mode(request))

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[LedgerEntry]) -> None:
        for entry in queryset:
            self.delete_model(request, entry)
