"""Category admin form and registration; the service layer owns every write."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, cast

from django import forms
from django.contrib import admin
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html

from apps.finance import selectors, services
from apps.finance.admin.wallets import ledger_link
from apps.finance.displays import category_path
from apps.finance.models import Category
from apps.vault import selectors as vault_reads
from apps.vault.admin_kit import StaleDeleteMixin, StaleFormMixin, record_token
from shared.privacy import request_mode

if TYPE_CHECKING:
    CategoryAdminBase = admin.ModelAdmin[Category]
    CategoryFormBase = forms.ModelForm[Category]
else:
    CategoryAdminBase = admin.ModelAdmin
    CategoryFormBase = forms.ModelForm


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
        label="Danh mục cha",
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
        return selectors.ordered_category_rows()

    def get_readonly_fields(
        self, request: HttpRequest, obj: Category | None = None
    ) -> tuple[str, ...]:
        return ("seeded",) if obj is None else ("flow", "seeded")

    @admin.display(description="danh mục cha")
    def parent_name(self, obj: Category) -> str:
        return obj.parent.name if obj.parent is not None else ""

    def record_name(self, obj: Category) -> str:
        return obj.name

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

    def _delete_token(self, request: HttpRequest, rows: Iterable[Model]) -> str:
        categories = sorted(rows, key=lambda row: str(row.pk))
        budgets = (
            selectors.budget_rows(mode=request_mode(request))
            .filter(category_id__in=[row.pk for row in categories])
            .order_by("pk")
        )
        return record_token([*categories, *budgets])

    def get_deleted_objects(
        self, objs: Iterable[Category], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        objects = list(objs)
        _, counts, permissions, protected = super().get_deleted_objects(objects, request)
        if protected:
            ids = [obj.pk for obj in objects]
            children = selectors.ordered_category_rows().filter(parent_id__in=ids)
            blocked = selectors.categories_with_ledger_entries(ids)
            blocked_repeats = selectors.categories_with_recurring(ids)
            protected = list(children.values_list("name", flat=True))
            protected.extend(
                format_html(
                    "{} {}",
                    services.CategoryHasEntries.public_message,
                    ledger_link("category", pk),
                )
                for pk in ids
                if pk in blocked
            )
            protected.extend(
                format_html(
                    '{} <a href="{}">Khoản lặp lại</a>',
                    services.CategoryInRepeat.public_message,
                    reverse("admin:finance_recurring_changelist"),
                )
                for pk in ids
                if pk in blocked_repeats
            )
        return [self._describe(obj) for obj in objects], counts, permissions, protected

    def delete_model(self, request: HttpRequest, obj: Category) -> None:
        services.delete_category(obj.pk)
