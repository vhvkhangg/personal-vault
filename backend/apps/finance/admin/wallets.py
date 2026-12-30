"""Wallet admin form and registration; the service layer owns every write."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html

from apps.finance import selectors, services
from apps.finance.admin.wallet_checks import WalletChecksAdminMixin
from apps.finance.models import DEFAULT_CURRENCY_CODE, Wallet
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import DateBox, EntryAdminMixin, NamedEntryForm
from apps.vault.models import Currency, NameLanguage
from shared.money import display_amount, format_amount
from shared.privacy import request_mode

WALLET_DATE_REQUIRED = "Cần ngày bắt đầu."

if TYPE_CHECKING:
    from django.db.models.fields.related import RelatedField
    from django.utils.functional import _StrOrPromise

    WalletAdminBase = admin.ModelAdmin[Wallet]
else:
    WalletAdminBase = admin.ModelAdmin


def currency_label(currency: Currency) -> str:
    return f"{currency.code} · {currency.name_vi}"


def ledger_link(parameter: str, pk: UUID) -> str:
    return format_html(
        '<a href="{}?{}={}">Giao dịch</a>',
        reverse("admin:finance_ledgerentry_changelist"),
        parameter,
        pk,
    )


class WalletForm(NamedEntryForm):
    opening_balance_text = forms.CharField(
        label="Số dư đầu",
        widget=forms.TextInput(attrs={"inputmode": "decimal"}),
        help_text=(
            "Ví dụ: 1500000 (VND), -12.34 (USD); số âm cho thẻ tín dụng hay khoản nợ; "
            "không dùng dấu ngăn hàng nghìn"
        ),
        error_messages={"required": services.InvalidWalletAmount.public_message},
    )
    opened_on = forms.DateField(
        label="Ngày bắt đầu",
        required=False,
        widget=DateBox,
        help_text="Ví dụ: 29/12/2026. Ngày tính số dư đầu. Để trống: hôm nay.",
        error_messages={"required": WALLET_DATE_REQUIRED},
    )

    class Meta:
        model = Wallet
        fields = [
            "wallet_type",
            "currency",
            "opening_balance_text",
            "opened_on",
            "closed",
            "mail_tails",
            "note",
        ]
        widgets = {"mail_tails": forms.TextInput(attrs={"autocomplete": "off"})}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Tiền mặt")
        if not self.instance._state.adding:
            self.fields["opened_on"].required = True
            self.fields["opened_on"].help_text = "Ví dụ: 29/12/2026. Ngày tính số dư đầu."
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

    def clean_mail_tails(self) -> str:
        raw: str = self.cleaned_data["mail_tails"]
        try:
            return services.check_mail_tails(raw)
        except services.InvalidMailTails as error:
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
            (currency.pk, currency_label(currency)) for currency in currencies.order_by(*ordering)
        ]


class CurrencyChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: Currency) -> str:
        return currency_label(obj)


@admin.register(Wallet)
class WalletAdmin(WalletChecksAdminMixin, EntryAdminMixin, WalletAdminBase):
    change_list_template = "finance/wallet_change_list.html"
    form = WalletForm
    list_display = [
        "primary_name",
        "wallet_type",
        "currency_code",
        "balance_text",
        "waiting_mails_link",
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
        vnd = currencies.filter(code=DEFAULT_CURRENCY_CODE).values_list("pk", flat=True).first()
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
        return currency_label(obj.currency)

    @admin.display(description="số dư")
    def balance_text(self, obj: Wallet) -> str:
        amount = display_amount(obj.balance, minor_units=obj.currency.minor_units)
        return f"{amount} {obj.currency.code}"

    @admin.display(description="số dư hiện tại")
    def current_balance(self, obj: Wallet) -> str:
        return self.balance_text(obj)

    @admin.display(description="giao dịch")
    def ledger_link(self, obj: Wallet) -> str:
        return ledger_link("wallet", obj.pk)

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
                note=data['note'], mail_tails=data['mail_tails'],
            )  # fmt: skip
        obj.pk = saved.pk

    def format_delete_refusal(self, obj: Wallet, error: vault_reads.VaultError) -> str:
        if isinstance(error, services.WalletHasRepeats):
            return format_html(
                '{} <a href="{}">Khoản lặp lại</a>',
                error.public_message,
                reverse("admin:finance_recurring_changelist"),
            )
        return format_html("{} {}", error.public_message, ledger_link("wallet", obj.pk))
