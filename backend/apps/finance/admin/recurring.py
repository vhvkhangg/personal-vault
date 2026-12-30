"""Repeat admin form, turn history and registration; the service layer owns every write."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.views.main import ChangeList
from django.core.exceptions import PermissionDenied
from django.db.models import Model, Q, QuerySet
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.urls import path, reverse
from django.utils import timezone

from apps.finance import displays, recurring, selectors, services
from apps.finance.admin.helpers import single_value
from apps.finance.admin.ledger import LedgerCategoryChoice, LedgerWalletChoice
from apps.finance.models import (
    RECURRING_EVERY_MAX,
    RECURRING_EVERY_MIN,
    LedgerFlow,
    Recurring,
    RepeatUnit,
    TurnState,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import (
    STALE_CHECK_FIELD,
    DateBox,
    StaleDeleteMixin,
    StaleFormMixin,
    WholeNumberField,
    record_token,
)
from shared.money import format_amount
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    RecurringAdminBase = admin.ModelAdmin[Recurring]
    RecurringFormBase = forms.ModelForm[Recurring]
else:
    RecurringAdminBase = admin.ModelAdmin
    RecurringFormBase = forms.ModelForm


@dataclass(frozen=True, slots=True)
class _TurnRowView:
    due_on: str
    date_text: str
    status_label: str
    entry_url: str
    entry_text: str
    entry_deleted: bool
    can_reopen: bool
    state_token: str


class RecurringForm(RecurringFormBase):
    name = forms.CharField(
        label="Tên",
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text="Ví dụ: Tiền nhà. Cũng là ghi chú của giao dịch.",
        error_messages={"required": services.InvalidRecurringName.public_message},
    )
    flow = forms.ChoiceField(label="Loại", choices=LedgerFlow.choices)
    wallet = LedgerWalletChoice(queryset=None, label="Ví")
    amount = forms.CharField(
        label="Số tiền",
        required=False,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
        help_text="Để trống nếu mỗi lần một khác, ví dụ tiền điện.",
    )
    category = LedgerCategoryChoice(
        queryset=None,
        required=False,
        label="Danh mục",
        help_text="Không biết chọn gì thì chọn Khác.",
    )
    to_wallet = LedgerWalletChoice(queryset=None, required=False, label="Đến ví")
    unit = forms.ChoiceField(label="Lặp lại", choices=RepeatUnit.choices)
    every = WholeNumberField(
        label="Cách mấy kỳ",
        min_value=RECURRING_EVERY_MIN,
        max_value=RECURRING_EVERY_MAX,
        initial=1,
        help_text="1: kỳ nào cũng có. 3 với Mỗi tháng: ba tháng một lần.",
        error_messages={
            "required": services.InvalidRecurringEvery.public_message,
            "invalid": services.InvalidRecurringEvery.public_message,
            "min_value": services.InvalidRecurringEvery.public_message,
            "max_value": services.InvalidRecurringEvery.public_message,
        },
    )
    first_on = forms.DateField(
        label="Ngày đầu tiên",
        widget=DateBox,
        help_text=(
            "Ví dụ: 29/12/2026. Các lần sau tính từ ngày này. Ngày 31 thì tháng ngắn dùng ngày "
            "cuối tháng. Ngày đã qua cũng được: app chỉ nhắc từ hôm nay."
        ),
        error_messages={"required": "Cần ngày đầu tiên."},
    )
    last_on = forms.DateField(
        label="Ngày cuối",
        required=False,
        widget=DateBox,
        help_text=(
            "Ví dụ: 29/12/2026. Để trống nếu chưa biết khi nào hết. "
            "Ví dụ trả góp: ngày của lần cuối."
        ),
    )

    class Meta:
        model = Recurring
        fields = list(services.RECURRING_FIELDS)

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
            self.initial.setdefault("unit", RepeatUnit.MONTH)
            self.initial.setdefault("every", 1)
            open_ids = list(choices.values_list("pk", flat=True)[:2])
            if len(open_ids) == 1:
                self.initial.setdefault("wallet", open_ids[0])
            elif not open_ids:
                self.fields[
                    "wallet"
                ].help_text = "Chưa có ví đang dùng: thêm ví ở Tài chính → Ví trước."
        else:
            repeat = self.instance
            choices = wallets.filter(
                Q(closed=False) | Q(pk__in=[repeat.wallet_id, repeat.to_wallet_id])
            )
            self.initial["amount"] = (
                format_amount(repeat.amount, minor_units=repeat.wallet.currency.minor_units)
                if repeat.amount is not None
                else ""
            )
        offered_wallets = list(choices)
        for key in ("wallet", "to_wallet"):
            field = cast(LedgerWalletChoice, self.fields[key])
            field.queryset = wallets
            field.widget.choices = [
                ("", field.empty_label),
                *((wallet.pk, field.label_from_instance(wallet)) for wallet in offered_wallets),
            ]
        cast(
            LedgerCategoryChoice, self.fields["category"]
        ).queryset = selectors.ledger_category_options()

    def values(self) -> dict[str, Any]:
        data = self.cleaned_data
        values: dict[str, Any] = {key: data[key] for key in services.RECURRING_FIELDS}
        for key in ("wallet", "to_wallet", "category"):
            values[key] = data[key].pk if data[key] is not None else None
        values["amount"] = data["amount"] or None
        if self.instance._state.adding:
            return values
        changes = {key: value for key, value in values.items() if key in self.changed_data}
        if "wallet" in changes:
            changes["amount"] = values["amount"]
        return changes

    def _post_clean(self) -> None:
        if self.errors:
            return
        recurring_id = None if self.instance._state.adding else self.instance.pk
        try:
            services.check_recurring(
                mode=self.mode, now=self.now, values=self.values(), recurring_id=recurring_id
            )
        except vault_reads.VaultError as error:
            self.add_error(None, error.public_message)


@admin.register(Recurring)
class RecurringAdmin(StaleDeleteMixin, StaleFormMixin, RecurringAdminBase):
    change_form_template = "finance/recurring_change_form.html"
    form = RecurringForm
    list_display = [
        "name",
        "flow",
        "wallet_text",
        "category_text",
        "amount_text",
        "schedule_text",
        "next_due_text",
        "last_on_text",
    ]
    list_filter = ["flow"]
    show_facets = admin.ShowFacets.NEVER

    def get_urls(self) -> list[URLPattern]:
        reopen = path(
            "<path:object_id>/reopen/",
            self.admin_site.admin_view(self.reopen_turn_view),
            name="finance_recurring_reopen",
        )
        return [reopen, *super().get_urls()]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Recurring]:
        mode = request_mode(request)
        return selectors.with_recurring_wallet_names(
            selectors.recurring_rows(mode=mode), mode=mode
        ).order_by("name", "pk")

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        page = super().get_changelist_instance(request)
        rows = list(page.result_list)
        next_due = recurring.next_due_for_list(
            rows, mode=request_mode(request), today=timezone.localdate(vault.clock.now())
        )
        for row in rows:
            row.next_due = next_due.get(row.pk)
        return page

    def get_form(
        self,
        request: HttpRequest,
        obj: Recurring | None = None,
        change: bool = False,
        **kwargs: Any,
    ) -> type[RecurringForm]:
        form_class = cast(type[RecurringForm], super().get_form(request, obj, change, **kwargs))
        mode = request_mode(request)

        class RequestRecurringForm(form_class):  # type: ignore[valid-type, misc]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, mode=mode, **kwargs)

        return cast(type[RecurringForm], RequestRecurringForm)

    @admin.display(description="ví")
    def wallet_text(self, obj: Recurring) -> str:
        return displays.wallet_text(obj)

    @admin.display(description="danh mục")
    def category_text(self, obj: Recurring) -> str:
        return displays.category_text(obj)

    @admin.display(description="số tiền")
    def amount_text(self, obj: Recurring) -> str:
        return displays.recurring_amount_text(obj)

    @admin.display(description="lặp lại")
    def schedule_text(self, obj: Recurring) -> str:
        return displays.recurring_schedule_text(obj)

    @admin.display(description="lần tới")
    def next_due_text(self, obj: Recurring) -> str:
        due = getattr(obj, "next_due", None)
        return f"{due:%d/%m/%Y}" if due is not None else "—"

    @admin.display(description="ngày cuối")
    def last_on_text(self, obj: Recurring) -> str:
        return f"{obj.last_on:%d/%m/%Y}" if obj.last_on is not None else "—"

    def record_name(self, obj: Recurring) -> str:
        return obj.name

    def save_model(
        self, request: HttpRequest, obj: Recurring, form: RecurringForm, change: bool
    ) -> None:
        mode, values = request_mode(request), form.values()
        if change:
            saved = services.update_recurring(obj.pk, mode=mode, now=form.now, changes=values)
        else:
            saved = services.create_recurring(
                mode=mode,
                now=form.now,
                name=values["name"],
                flow=values["flow"],
                wallet_id=values["wallet"],
                amount=values["amount"],
                category_id=values["category"],
                to_wallet_id=values["to_wallet"],
                unit=values["unit"],
                every=values["every"],
                first_on=values["first_on"],
                last_on=values["last_on"],
            )
        obj.pk = saved.pk

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: Recurring | None = None,
    ) -> Any:
        if obj is not None:
            mode = request_mode(request)
            today = timezone.localdate(vault.clock.now())
            show_all = request.GET.get("turns") == "all"
            history = recurring.recurring_turns(
                obj,
                mode=mode,
                today=today,
                limit=None if show_all else recurring.RECENT_TURNS_LIMIT,
            )
            views: list[_TurnRowView] = []
            for item in history.rows:
                entry_url = (
                    reverse("admin:finance_ledgerentry_change", args=[item.entry.pk])
                    if item.entry is not None
                    else ""
                )
                entry_text = displays.look_alike_text(item.entry) if item.entry is not None else ""
                views.append(
                    _TurnRowView(
                        due_on=item.due_on.isoformat(),
                        date_text=f"{item.due_on:%d/%m/%Y}",
                        status_label=item.state.label,
                        entry_url=entry_url,
                        entry_text=entry_text,
                        entry_deleted=(item.state is TurnState.RECORDED and item.entry is None),
                        can_reopen=item.can_reopen,
                        state_token=item.state_token,
                    )
                )
            context.update(
                {
                    "turn_rows": tuple(views),
                    "has_more_turns": history.has_more,
                    "turns_all": show_all,
                    "can_reopen": self.has_change_permission(request, obj),
                    "reopen_url": reverse("admin:finance_recurring_reopen", args=[obj.pk]),
                }
            )
        return super().render_change_form(request, context, add, change, form_url, obj)

    def reopen_turn_view(self, request: HttpRequest, object_id: str) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied
        try:
            recurring_id = UUID(object_id)
        except ValueError:
            raise Http404 from None
        mode = request_mode(request)
        try:
            repeat = recurring.get_recurring(recurring_id, mode=mode)
        except recurring.RecurringNotFound:
            raise Http404 from None

        change_url = reverse("admin:finance_recurring_change", args=[repeat.pk])
        if single_value(request.POST, "turns") == "all":
            change_url = f"{change_url}?turns=all"

        raw_due = single_value(request.POST, "due_on")
        token = single_value(request.POST, STALE_CHECK_FIELD)
        if not raw_due or len(raw_due) != 10 or not token:
            messages.warning(request, services.TurnChangedMeanwhile.public_message)
            return HttpResponseRedirect(change_url)
        try:
            due_on = date.fromisoformat(raw_due)
        except ValueError:
            messages.warning(request, services.TurnChangedMeanwhile.public_message)
            return HttpResponseRedirect(change_url)

        try:
            services.reopen_turn(
                repeat.pk,
                due_on,
                mode=mode,
                now=vault.clock.now(),
                expected_state=token,
            )
        except services.TurnChangedMeanwhile as error:
            messages.warning(request, error.public_message)
            return HttpResponseRedirect(change_url)

        messages.success(request, f"Đã đưa ngày {due_on:%d/%m/%Y} về Cần xem lại.")
        return HttpResponseRedirect(change_url)

    def _describe(self, repeat: Recurring) -> str:
        parts = (
            repeat.name,
            repeat.get_flow_display(),
            displays.wallet_text(repeat),
            displays.recurring_amount_text(repeat),
        )
        return " · ".join(part for part in parts if part)

    def _delete_token(self, request: HttpRequest, rows: Iterable[Model]) -> str:
        repeats = sorted(rows, key=lambda row: str(row.pk))
        turns = (
            selectors.recurring_turn_rows(mode=request_mode(request))
            .filter(recurring_id__in=[row.pk for row in repeats])
            .order_by("pk")
        )
        return record_token([*repeats, *turns])

    def get_deleted_objects(
        self, objs: Iterable[Recurring], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        objects = list(objs)
        return [self._describe(obj) for obj in objects], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: Recurring) -> None:
        services.delete_recurring(obj.pk, mode=request_mode(request))

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Recurring]) -> None:
        for repeat in queryset:
            self.delete_model(request, repeat)
