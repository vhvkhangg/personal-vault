"""Finance admin forms; the service layer owns every write."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import TYPE_CHECKING, Any, cast

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest

from apps.finance import selectors, services
from apps.finance.models import Category, Wallet
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import EntryAdminMixin, NamedEntryForm
from apps.vault.models import Currency, NameLanguage
from shared.money import display_amount, format_amount
from shared.privacy import PrivacyMode, request_mode

WALLET_DATE_REQUIRED = "Cần ngày bắt đầu."

if TYPE_CHECKING:
    from django.db.models.fields.related import RelatedField
    from django.utils.functional import _StrOrPromise

    WalletAdminBase = admin.ModelAdmin[Wallet]
    CategoryAdminBase = admin.ModelAdmin[Category]
    CategoryFormBase = forms.ModelForm[Category]
else:
    WalletAdminBase = CategoryAdminBase = admin.ModelAdmin
    CategoryFormBase = forms.ModelForm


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
        try:
            return services.check_opened_on(opened_on)
        except services.InvalidWalletDate as error:
            raise forms.ValidationError(error.public_message) from None

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        currency, text = data.get("currency"), data.get("opening_balance_text")
        if currency is None or text is None:
            return data
        try:
            if self.instance._state.adding or "opening_balance_text" in self.changed_data:
                services.check_opening_balance(text, currency=currency)
            elif currency.pk != self.instance.currency_id:
                services.check_currency_change(
                    self.instance.opening_balance,
                    old_currency=self.instance.currency,
                    new_currency=currency,
                )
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
class WalletAdmin(EntryAdminMixin, WalletAdminBase):
    form = WalletForm
    list_display = [
        "primary_name",
        "wallet_type",
        "currency_code",
        "balance_text",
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
        return tuple(fields)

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

    @admin.display(description="số dư đầu")
    def balance_text(self, obj: Wallet) -> str:
        amount = display_amount(obj.opening_balance, minor_units=obj.currency.minor_units)
        return f"{amount} {obj.currency.code}"

    def save_model(self, request: HttpRequest, obj: Wallet, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {
            **data,
            "currency": data["currency"].pk,
            "opening_balance": data["opening_balance_text"],
        }
        if change:
            changes = {
                key: values[key]
                for key in services.WALLET_FIELDS
                if ("opening_balance_text" if key == "opening_balance" else key)
                in form.changed_data
            }
            saved = services.update_wallet(obj.pk, mode=mode, now=now, changes=changes)
        else:
            saved = services.create_wallet(
                mode=mode, now=now, names=[vault.NewName(data['name'], NameLanguage.VI)],
                wallet_type=data['wallet_type'], currency_id=values['currency'],
                opening_balance=values['opening_balance'], opened_on=data['opened_on'],
                note=data['note'],
            )  # fmt: skip
        obj.pk = saved.pk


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

    def __init__(self, *args: Any, mode: PrivacyMode, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.mode = mode
        rows = selectors.ordered_category_rows(mode=mode)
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
                    data['name'], mode=self.mode, flow=flow,
                    parent_id=parent.pk if parent is not None else None, exclude=exclude,
                )  # fmt: skip
            except vault_reads.VaultError as error:
                self.add_error(None, error.public_message)
        return data


@admin.register(Category)
class CategoryAdmin(CategoryAdminBase):
    form = CategoryForm
    list_display = ["name", "flow", "parent_name", "seeded"]
    list_filter = ["flow"]
    actions = None  # Delete one category at a time; a parent blocks until its children move.

    def get_queryset(self, request: HttpRequest) -> QuerySet[Category]:
        return selectors.ordered_category_rows(mode=request_mode(request)).select_related("parent")

    def get_readonly_fields(
        self, request: HttpRequest, obj: Category | None = None
    ) -> tuple[str, ...]:
        return ("seeded",) if obj is None else ("flow", "seeded")

    def get_form(
        self, request: HttpRequest, obj: Category | None = None, change: bool = False, **kwargs: Any
    ) -> type[CategoryForm]:
        form_class = cast(type[CategoryForm], super().get_form(request, obj, change, **kwargs))
        mode = request_mode(request)

        class RequestCategoryForm(form_class):  # type: ignore[valid-type, misc]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, mode=mode, **kwargs)

        return cast(type[CategoryForm], RequestCategoryForm)

    @admin.display(description="danh mục cha")
    def parent_name(self, obj: Category) -> str:
        return obj.parent.name if obj.parent is not None else ""

    def save_model(self, request: HttpRequest, obj: Category, form: Any, change: bool) -> None:
        data, mode = form.cleaned_data, request_mode(request)
        parent_id = data["parent"].pk if data["parent"] is not None else None
        if change:
            values = {"name": data["name"], "parent": parent_id}
            changes = {
                key: values[key] for key in services.CATEGORY_FIELDS if key in form.changed_data
            }
            saved = services.update_category(obj.pk, mode=mode, changes=changes)
        else:
            saved = services.create_category(
                mode=mode, name=data["name"], flow=data["flow"], parent_id=parent_id
            )
        obj.pk = saved.pk

    def get_deleted_objects(
        self, objs: Iterable[Category], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        objects = list(objs)
        deleted, counts, permissions, protected = super().get_deleted_objects(objects, request)
        if protected:
            rows = selectors.ordered_category_rows(mode=request_mode(request))
            children = rows.filter(parent_id__in=[obj.pk for obj in objects])
            protected = list(children.values_list("name", flat=True)) or protected
        return deleted, counts, permissions, protected

    def delete_model(self, request: HttpRequest, obj: Category) -> None:
        services.delete_category(obj.pk, mode=request_mode(request))
