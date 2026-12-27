"""Finance admin forms; the service layer owns every write."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.options import IS_POPUP_VAR
from django.contrib.admin.utils import flatten_fieldsets, unquote
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import ForeignKey, Q, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from apps.finance import checks, displays, duplicates, reports, selectors, services
from apps.finance.admin_wallet_checks import WalletChecksAdminMixin
from apps.finance.displays import category_path, ledger_rate
from apps.finance.models import Category, LedgerEntry, LedgerFlow, Wallet, WalletCheck
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import (
    STALE_CHECK_FIELD,
    EntryAdminMixin,
    NamedEntryForm,
    StaleDeleteMixin,
    StaleFormMixin,
    record_token,
)
from apps.vault.models import Currency, NameLanguage
from shared.ids import made_at
from shared.money import display_amount, format_amount
from shared.privacy import PrivacyMode, request_mode

WALLET_DATE_REQUIRED = "Cần ngày bắt đầu."
DUPLICATE_PAGE_LIMIT = 50
DUPLICATES_MARKED_MESSAGE = (
    "Đã ghi là không trùng. Muốn app hỏi lại thì mở một giao dịch trong nhóm và bỏ chọn "
    "“Không trùng”."
)
DUPLICATES_STALE_MESSAGE = (
    "Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa ghi gì. Đây là bản mới nhất: xem lại, rồi bấm “Không trùng” lần nữa nếu đúng."
)
DUPLICATES_DELETE_STALE_MESSAGE = (
    "Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi bấm “Xóa” lần nữa nếu vẫn cần."
)
CHECK_DIFFERENCE_FIELD = "pv_difference"
_CHECK_DETAIL_CACHE_ATTR = "_pv_ledger_check_detail"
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

if TYPE_CHECKING:
    from django.db.models.fields.related import RelatedField
    from django.urls.resolvers import URLPattern
    from django.utils.functional import _StrOrPromise

    WalletAdminBase = admin.ModelAdmin[Wallet]
    CategoryAdminBase = admin.ModelAdmin[Category]
    CategoryFormBase = forms.ModelForm[Category]
    LedgerFormBase = forms.ModelForm[LedgerEntry]
    LedgerAdminBase = admin.ModelAdmin[LedgerEntry]
    LedgerWalletFieldBase = forms.ModelChoiceField[Wallet]
else:
    WalletAdminBase = CategoryAdminBase = admin.ModelAdmin
    CategoryFormBase = LedgerFormBase = forms.ModelForm
    LedgerAdminBase = admin.ModelAdmin
    LedgerWalletFieldBase = forms.ModelChoiceField


class WalletForm(NamedEntryForm):
    opening_balance_text = forms.CharField(
        label="số dư đầu",
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
        help_text=(
            "Ví dụ: 1500000 (VND), -12.34 (USD); số âm cho thẻ tín dụng hay khoản nợ; "
            "không dùng dấu ngăn hàng nghìn"
        ),
        error_messages={"required": services.InvalidWalletAmount.public_message},
    )
    opened_on = forms.DateField(
        label="ngày bắt đầu",
        required=False,
        help_text="Ngày tính số dư đầu. Để trống: hôm nay.",
        error_messages={"required": WALLET_DATE_REQUIRED},
    )

    class Meta:
        model = Wallet
        fields = ["wallet_type", "currency", "opening_balance_text", "opened_on", "closed", "note"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Tiền mặt")
        if not self.instance._state.adding:
            self.fields["opened_on"].required = True
            self.fields["opened_on"].help_text = "Ngày tính số dư đầu."
            self.initial["opening_balance_text"] = format_amount(
                self.instance.opening_balance, minor_units=self.instance.currency.minor_units
            )

    def clean_opened_on(self) -> date | None:
        opened_on: date | None = self.cleaned_data["opened_on"]
        if opened_on is None:
            return None
        if not self.instance._state.adding and opened_on == self.instance.opened_on:
            return opened_on
        try:
            return services.check_opened_on(opened_on, now=vault.clock.now())
        except (services.InvalidWalletDate, services.WalletDateAfterToday) as error:
            raise forms.ValidationError(error.public_message) from None

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        adding = self.instance._state.adding
        currency = data.get("currency") if adding else self.instance.currency
        text = data.get("opening_balance_text")
        if currency is None or text is None:
            return data
        if not adding:
            currency_id = self.instance.currency_id
            currency_key = self.add_prefix("currency")
            if currency_key in self.data:
                try:
                    currency_id = UUID(self.data[currency_key])
                except ValueError:
                    self.add_error(None, services.InvalidWalletValue.public_message)
                    return data
            try:
                services.check_wallet_entry_guards(
                    self.instance,
                    currency_id=currency_id,
                    opened_on=data.get("opened_on") or self.instance.opened_on,
                )
            except services.WalletCurrencyFixed as error:
                self.add_error(None, error.public_message)
                return data
            except services.WalletStartAfterEntries as error:
                self.add_error("opened_on", error.public_message)
                return data
        try:
            if adding or "opening_balance_text" in self.changed_data:
                services.check_opening_balance(text, currency=currency)
        except vault_reads.VaultError as error:
            self.add_error("opening_balance_text", error.public_message)
        return data


def _currency_label(currency: Currency) -> str:
    return f"{currency.code} · {currency.name_vi}"


class CurrencyFilter(admin.RelatedOnlyFieldListFilter):
    def field_choices(
        self,
        field: RelatedField[Any, Any],
        request: HttpRequest,
        model_admin: admin.ModelAdmin[Any],
    ) -> list[tuple[Any, _StrOrPromise]]:
        currency_ids = model_admin.get_queryset(request).order_by().values("currency_id").distinct()
        ordering = self.field_admin_ordering(field, request, model_admin)
        currencies = selectors.currency_options(mode=request_mode(request)).filter(
            pk__in=currency_ids
        )
        return [
            (currency.pk, _currency_label(currency)) for currency in currencies.order_by(*ordering)
        ]


class CurrencyChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: Currency) -> str:
        return _currency_label(obj)


@admin.register(Wallet)
class WalletAdmin(WalletChecksAdminMixin, EntryAdminMixin, WalletAdminBase):
    change_list_template = "finance/wallet_change_list.html"
    form = WalletForm
    list_display = [
        "primary_name",
        "wallet_type",
        "currency_code",
        "balance_text",
        "check_link",
        "ledger_link",
        "opened_on",
        "closed",
    ]

    list_filter = ["wallet_type", ("currency", CurrencyFilter), "closed"]
    show_facets = admin.ShowFacets.NEVER

    def get_queryset(self, request: HttpRequest) -> QuerySet[Wallet]:
        return selectors.ordered_wallet_admin_rows(mode=request_mode(request))

    def get_changeform_initial_data(self, request: HttpRequest) -> dict[str, str | list[str]]:
        initial = super().get_changeform_initial_data(request)
        currencies = selectors.currency_options(mode=request_mode(request))
        vnd = currencies.filter(code="VND").values_list("pk", flat=True).first()
        if vnd is not None:
            initial.setdefault("currency", str(vnd))
        return initial

    def get_fields(self, request: HttpRequest, obj: Wallet | None = None) -> tuple[str, ...]:
        fields = list(WalletForm.Meta.fields)
        if obj is None:
            fields.insert(0, "name")
            fields.remove("closed")
        else:
            fields[fields.index("currency")] = "currency_display"
            pos = fields.index("opened_on")
            fields[pos:pos] = ["current_balance", "check_link"]
        return tuple(fields)

    def get_readonly_fields(
        self, request: HttpRequest, obj: Wallet | None = None
    ) -> tuple[str, ...]:
        return ("currency_display", "current_balance", "check_link") if obj is not None else ()

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        kwargs["queryset"] = selectors.currency_options(mode=request_mode(request))
        return cast(
            CurrencyChoiceField,
            db_field.formfield(form_class=CurrencyChoiceField, **kwargs),
        )

    @admin.display(description="tiền tệ")
    def currency_code(self, obj: Wallet) -> str:
        return obj.currency.code

    @admin.display(description="tiền tệ")
    def currency_display(self, obj: Wallet) -> str:
        return _currency_label(obj.currency)

    @admin.display(description="số dư")
    def balance_text(self, obj: Wallet) -> str:
        amount = display_amount(obj.balance, minor_units=obj.currency.minor_units)
        return f"{amount} {obj.currency.code}"

    @admin.display(description="số dư hiện tại")
    def current_balance(self, obj: Wallet) -> str:
        return self.balance_text(obj)

    @admin.display(description="giao dịch")
    def ledger_link(self, obj: Wallet) -> str:
        return _ledger_link("wallet", obj.pk)

    def save_model(self, request: HttpRequest, obj: Wallet, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {**data, "opening_balance": data["opening_balance_text"]}
        if change:
            changes = {
                key: values[key]
                for key in services.WALLET_FIELDS
                if ("opening_balance_text" if key == "opening_balance" else key)
                in form.changed_data
            }
            saved = services.update_wallet(obj.pk, mode=mode, now=now, changes=changes)
            self.save_nsfw(request, saved, form)
        else:
            saved = services.create_wallet(
                mode=mode, now=now, names=[vault.NewName(data['name'], NameLanguage.VI)],
                wallet_type=data['wallet_type'], currency_id=data['currency'].pk,
                opening_balance=values['opening_balance'], opened_on=data['opened_on'],
                note=data['note'],
            )  # fmt: skip
        obj.pk = saved.pk

    def format_delete_refusal(self, obj: Wallet, error: vault_reads.VaultError) -> str:
        return format_html("{} {}", error.public_message, _ledger_link("wallet", obj.pk))


class CategoryParentSelect(forms.Select):
    def create_option(
        self, name: str, value: Any, label: Any, selected: bool, index: int,
        subindex: int | None = None, attrs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if value:  # only the empty option lacks a category instance
            option["attrs"]["data-flow"] = value.instance.flow
        return option


class CategoryChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    widget = CategoryParentSelect

    def label_from_instance(self, obj: Category) -> str:
        return f"{obj.get_flow_display()} · {obj.name}"


class CategoryForm(CategoryFormBase):
    parent = CategoryChoiceField(
        queryset=None,
        required=False,
        label="danh mục cha",
        help_text=(
            "Chỉ danh mục cấp trên cùng loại Thu/Chi. Danh mục đang có danh mục con "
            "thì không chuyển được."
        ),
        error_messages={"invalid_choice": services.InvalidCategoryParent.public_message},
    )

    class Meta:
        model = Category
        fields = ["name", "flow", "parent"]
        widgets = {"name": forms.TextInput(attrs={"autocomplete": "off"})}
        error_messages = {
            "name": {
                "required": services.InvalidCategoryName.public_message,
                "max_length": services.InvalidCategoryName.public_message,
            },
        }

    class Media:
        js = ("finance/category-parent.js",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        rows = selectors.ordered_category_rows()
        choices = rows.filter(parent__isnull=True)
        if not self.instance._state.adding:
            choices = (
                choices.none()
                if rows.filter(parent_id=self.instance.pk).exists()
                else choices.filter(flow=self.instance.flow).exclude(pk=self.instance.pk)
            )
        cast(CategoryChoiceField, self.fields["parent"]).queryset = choices

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        flow = data.get("flow") if self.instance._state.adding else self.instance.flow
        if "name" in data and "parent" in data and flow:
            parent = data["parent"]
            exclude = None if self.instance._state.adding else self.instance.pk
            try:
                data['name'] = services.check_category_name(
                    data['name'], flow=flow,
                    parent_id=parent.pk if parent is not None else None, exclude=exclude,
                )  # fmt: skip
            except vault_reads.VaultError as error:
                self.add_error(None, error.public_message)
        return data


@admin.register(Category)
class CategoryAdmin(StaleDeleteMixin, StaleFormMixin, CategoryAdminBase):
    form = CategoryForm
    list_display = ["name", "flow", "parent_name", "seeded"]
    list_filter = ["flow"]
    actions = None  # Delete one category at a time; a parent blocks until its children move.

    def get_queryset(self, request: HttpRequest) -> QuerySet[Category]:
        return selectors.ordered_category_rows().select_related("parent")

    def get_readonly_fields(
        self, request: HttpRequest, obj: Category | None = None
    ) -> tuple[str, ...]:
        return ("seeded",) if obj is None else ("flow", "seeded")

    @admin.display(description="danh mục cha")
    def parent_name(self, obj: Category) -> str:
        return obj.parent.name if obj.parent is not None else ""

    def save_model(self, request: HttpRequest, obj: Category, form: Any, change: bool) -> None:
        data = form.cleaned_data
        parent_id = data["parent"].pk if data["parent"] is not None else None
        if change:
            values = {"name": data["name"], "parent": parent_id}
            changes = {
                key: values[key] for key in services.CATEGORY_FIELDS if key in form.changed_data
            }
            saved = services.update_category(obj.pk, changes=changes)
        else:
            saved = services.create_category(
                name=data["name"], flow=data["flow"], parent_id=parent_id
            )
        obj.pk = saved.pk

    def _describe(self, category: Category) -> str:
        return f"{category.get_flow_display()} · {category_path(category)}"

    def get_deleted_objects(
        self, objs: Iterable[Category], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        objects = list(objs)
        _, counts, permissions, protected = super().get_deleted_objects(objects, request)
        if protected:
            ids = [obj.pk for obj in objects]
            children = selectors.ordered_category_rows().filter(parent_id__in=ids)
            blocked = selectors.categories_with_ledger_entries(ids)
            protected = list(children.values_list("name", flat=True))
            protected.extend(
                format_html(
                    "{} {}",
                    services.CategoryHasEntries.public_message,
                    _ledger_link("category", pk),
                )
                for pk in ids
                if pk in blocked
            )
        return [self._describe(obj) for obj in objects], counts, permissions, protected

    def delete_model(self, request: HttpRequest, obj: Category) -> None:
        services.delete_category(obj.pk)


def _ledger_link(parameter: str, pk: UUID) -> str:
    return format_html(
        '<a href="{}?{}={}">Giao dịch</a>',
        reverse("admin:finance_ledgerentry_changelist"),
        parameter,
        pk,
    )


class LedgerWalletChoice(LedgerWalletFieldBase):
    def label_from_instance(self, obj: Wallet) -> str:
        return f"{getattr(obj, vault_reads.PRIMARY_NAME, '') or ''} · {obj.currency.code}"


class LedgerCategoryChoice(CategoryChoiceField):
    def label_from_instance(self, obj: Category) -> str:
        return f"{obj.get_flow_display()} · {category_path(obj)}"


LEDGER_DATE_REQUIRED = "Cần ngày giao dịch."
LEDGER_ADD_DATE_HELP = "Để trống: hôm nay. Không sau hôm nay."


class LedgerForm(LedgerFormBase):
    flow = forms.ChoiceField(label="loại", choices=LedgerFlow.choices)
    wallet = LedgerWalletChoice(queryset=None, label="ví")
    amount = forms.CharField(
        label="số tiền", widget=forms.TextInput(attrs={"inputmode": "decimal"}),
        help_text=(
            "Ví dụ: 45000 (VND), 12.34 (USD). Luôn là số dương: Loại cho biết tiền vào hay ra. "
            "Không dùng dấu ngăn hàng nghìn."
        ),
        error_messages={"required": services.InvalidLedgerAmount.public_message},
    )  # fmt: skip
    category = LedgerCategoryChoice(
        queryset=None,
        required=False,
        label="danh mục",
        help_text="Không biết chọn gì thì chọn Khác.",
    )
    to_wallet = LedgerWalletChoice(queryset=None, required=False, label="đến ví")
    to_amount = forms.CharField(
        label="số tiền nhận", required=False,
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
        help_text=(
            "Chỉ khi hai ví khác tiền tệ, ví dụ 2540000 khi đổi 100 USD sang ví VND. "
            "Cùng tiền tệ thì để trống."
        ),
    )  # fmt: skip
    occurred_on = forms.DateField(
        label="ngày", required=False, help_text=LEDGER_ADD_DATE_HELP,
        error_messages={"required": LEDGER_DATE_REQUIRED},
    )  # fmt: skip
    note = forms.CharField(
        label="ghi chú", required=False, help_text="Ví dụ: Cà phê với bạn. Tối đa 200 ký tự.",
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
            self.fields["occurred_on"].help_text = "Không sau hôm nay."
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
            (currency.code, _currency_label(currency))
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


@dataclass(frozen=True, slots=True)
class _DuplicateRowView:
    date_text: str
    flow_text: str
    wallet_text: str
    category_text: str
    amount_text: str
    note: str
    entered_at: str
    change_url: str
    delete_url: str


@dataclass(frozen=True, slots=True)
class _DuplicateGroupView:
    rows: tuple[_DuplicateRowView, ...]
    entry_ids: str
    token: str


def _group_token(rows: Iterable[LedgerEntry]) -> str:
    return record_token(sorted(rows, key=lambda row: row.pk))


def _parse_entry_ids(raw: str) -> list[UUID] | None:
    ids: list[UUID] = []
    seen: set[UUID] = set()
    for part in raw.split(","):
        try:
            entry_id = UUID(part)
        except ValueError:
            return None
        if entry_id in seen:
            return None
        seen.add(entry_id)
        ids.append(entry_id)
    return ids


def _parse_query_uuid(request: HttpRequest, name: str) -> UUID | None:
    raw = request.GET.get(name)
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError:
        return None


@admin.register(LedgerEntry)
class LedgerEntryAdmin(StaleDeleteMixin, StaleFormMixin, LedgerAdminBase):
    change_list_template = "finance/ledger_change_list.html"
    form = LedgerForm
    list_display = ["occurred_on", "flow", "wallet_text", "category_text", "amount_text", "note"]
    list_filter = ["flow", LedgerWalletFilter, LedgerCurrencyFilter, LedgerCategoryFilter]
    date_hierarchy = "occurred_on"
    show_facets = admin.ShowFacets.NEVER

    def get_urls(self) -> list[URLPattern]:
        report = path(
            "report/", self.admin_site.admin_view(self.report_view), name="finance_ledger_report"
        )
        dups = path(
            "duplicates/",
            self.admin_site.admin_view(self.duplicates_view),
            name="finance_ledger_duplicates",
        )
        return [report, dups, *super().get_urls()]

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        count = duplicates.count_duplicate_groups(mode=request_mode(request))
        return super().changelist_view(request, {"duplicate_count": count, **(extra_context or {})})

    def _duplicate_group_view(self, group: tuple[LedgerEntry, ...]) -> _DuplicateGroupView:
        date_counts = Counter(entry.occurred_on for entry in group)
        token = _group_token(group)
        rows = []
        for entry in group:
            date_text = f"{entry.occurred_on:%d/%m/%Y}"
            if date_counts[entry.occurred_on] > 1:
                date_text = f"{date_text} (cùng ngày)"
            created = made_at(entry.pk)
            entered_at = f"{timezone.localtime(created):%d/%m/%Y %H:%M}" if created else "—"
            rows.append(
                _DuplicateRowView(
                    date_text=date_text,
                    flow_text=entry.get_flow_display(),
                    wallet_text=self.wallet_text(entry),
                    category_text=self.category_text(entry),
                    amount_text=self.amount_text(entry),
                    note=entry.note,
                    entered_at=entered_at,
                    change_url=reverse("admin:finance_ledgerentry_change", args=[entry.pk]),
                    delete_url=(
                        f"{reverse('admin:finance_ledgerentry_delete', args=[entry.pk])}"
                        f"?from=duplicates&group={token}"
                    ),
                )
            )
        return _DuplicateGroupView(
            rows=tuple(rows),
            entry_ids=",".join(str(entry.pk) for entry in group),
            token=token,
        )

    def duplicates_view(self, request: HttpRequest) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            mode = request_mode(request)
            entry_id = _parse_query_uuid(request, "entry")
            selected = (
                duplicates.duplicate_group_for(entry_id, mode=mode) if entry_id is not None else ()
            )
            if selected:
                groups: tuple[_DuplicateGroupView, ...] = (self._duplicate_group_view(selected),)
                total = 1
            else:
                found = duplicates.duplicate_groups(mode=mode, limit=DUPLICATE_PAGE_LIMIT)
                groups = tuple(self._duplicate_group_view(group) for group in found.groups)
                total = found.total
            context = {
                **self.admin_site.each_context(request),
                "title": "Giao dịch có thể trùng",
                "groups": groups,
                "total": total,
                "can_change": self.has_change_permission(request),
            }
            return TemplateResponse(request, "finance/ledger_duplicates.html", context)
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        ids = _parse_entry_ids(request.POST.get("entries", ""))
        token = request.POST.get(STALE_CHECK_FIELD)
        marked = False
        if ids and token:
            with transaction.atomic():
                rows = list(self.get_queryset(request).filter(pk__in=ids))
                if len(rows) == len(ids) and token == _group_token(rows):
                    services.mark_not_duplicates(ids, mode=request_mode(request))
                    marked = True
        if marked:
            messages.success(request, DUPLICATES_MARKED_MESSAGE)
        else:
            messages.warning(request, DUPLICATES_STALE_MESSAGE)
        return HttpResponseRedirect(reverse("admin:finance_ledger_duplicates"))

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

    def get_queryset(self, request: HttpRequest) -> QuerySet[LedgerEntry]:
        mode = request_mode(request)
        return selectors.with_ledger_wallet_names(
            selectors.list_ledger_entries(mode=mode), mode=mode
        )

    def get_fields(self, request: HttpRequest, obj: LedgerEntry | None = None) -> tuple[str, ...]:
        extra = ("not_duplicate",) if obj is not None and obj.not_duplicate else ()
        return (*services.LEDGER_FIELDS, *extra, *self.get_readonly_fields(request, obj))

    def get_readonly_fields(
        self, request: HttpRequest, obj: LedgerEntry | None = None
    ) -> tuple[str, ...]:
        return ("rate_text",) if obj is not None and ledger_rate(obj) else ()

    def _permitted_check_id(self, request: HttpRequest) -> UUID | None:
        if not (
            request.user.has_perm("finance.view_wallet")
            or request.user.has_perm("finance.change_wallet")
        ):
            return None
        return _parse_query_uuid(request, "check")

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

    def get_changeform_initial_data(self, request: HttpRequest) -> dict[str, str | list[str]]:
        initial = super().get_changeform_initial_data(request)
        initial.pop("check", None)
        detail = self._check_detail(request)
        if detail is None or detail.result.state is not checks.CheckState.OFF:
            return initial
        check = detail.result.check
        wallet = check.wallet
        if wallet.closed:
            return initial
        initial["wallet"] = str(wallet.pk)
        initial["occurred_on"] = check.checked_on.isoformat()
        diff = detail.result.difference
        if diff is not None:
            initial["flow"] = LedgerFlow.INCOME if diff > 0 else LedgerFlow.EXPENSE
            if not detail.entered_after:
                initial["amount"] = format_amount(
                    abs(diff), minor_units=wallet.currency.minor_units
                )
        return initial

    def _uses_difference_field(self, request: HttpRequest) -> bool:
        detail = self._check_detail(request)
        return (detail is not None and detail.result.state is checks.CheckState.OFF) or (
            request.method == "POST" and CHECK_DIFFERENCE_FIELD in request.POST
        )

    def get_fieldsets(self, request: HttpRequest, obj: Any = None) -> Any:
        fieldsets = list(super().get_fieldsets(request, obj))
        if obj is None and self._uses_difference_field(request):
            name, options = fieldsets[-1]
            fieldsets[-1] = (
                name,
                {**options, "fields": (*options["fields"], CHECK_DIFFERENCE_FIELD)},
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
        if fields is not None and CHECK_DIFFERENCE_FIELD in fields:
            kwargs["fields"] = [name for name in fields if name != CHECK_DIFFERENCE_FIELD]
        form_class = cast(type[LedgerForm], super().get_form(request, obj, change, **kwargs))
        mode = request_mode(request)
        detail = None if change else self._check_detail(request)
        has_difference_field = False if change else self._uses_difference_field(request)
        expected_difference = (
            str(detail.result.difference)
            if detail is not None
            and detail.result.state is checks.CheckState.OFF
            and detail.result.difference is not None
            else None
        )

        class RequestLedgerForm(form_class):  # type: ignore[valid-type, misc]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, mode=mode, **kwargs)
                if has_difference_field:
                    self.fields[CHECK_DIFFERENCE_FIELD] = forms.CharField(
                        required=False, widget=forms.HiddenInput, initial=expected_difference or ""
                    )

            def clean(self) -> dict[str, Any]:
                data: dict[str, Any] = super().clean() or {}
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

    @admin.display(description="tỷ giá")
    def rate_text(self, obj: LedgerEntry) -> str:
        return ledger_rate(obj)

    def save_model(
        self, request: HttpRequest, obj: LedgerEntry, form: LedgerForm, change: bool
    ) -> None:
        mode, values = request_mode(request), form.values()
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

    def delete_view(
        self,
        request: HttpRequest,
        object_id: str,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.GET.get("from") != "duplicates":
            return super().delete_view(request, object_id, extra_context)
        with transaction.atomic():
            obj = self.get_object(request, unquote(object_id))
            if obj is not None and self.has_delete_permission(request, obj):
                group = duplicates.duplicate_group_for(obj.pk, mode=request_mode(request))
                token = request.GET.get("group")
                if not group or not token or token != _group_token(group):
                    messages.warning(request, DUPLICATES_DELETE_STALE_MESSAGE)
                    return HttpResponseRedirect(reverse("admin:finance_ledger_duplicates"))
            return super().delete_view(request, object_id, extra_context)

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

    def response_add(
        self, request: HttpRequest, obj: LedgerEntry, post_url_continue: str | None = None
    ) -> HttpResponse:
        return self._clean_addanother_redirect(
            request, super().response_add(request, obj, post_url_continue)
        )

    def response_change(self, request: HttpRequest, obj: LedgerEntry) -> HttpResponse:
        return self._clean_addanother_redirect(request, super().response_change(request, obj))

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
