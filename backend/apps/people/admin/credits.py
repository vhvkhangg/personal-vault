"""Admin for credits (PRIVATE-mode tool); writes through the services. A credit is added
here (the work pages link to this form with the work chosen) and edited or removed here."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest

from apps.people import selectors, services
from apps.people.models import CHARACTER_MAX_LENGTH, Credit
from apps.vault import services as vault
from apps.vault.admin_kit import EntryChoiceField
from apps.vault.models import NAME_MAX_LENGTH
from shared.privacy import request_mode

if TYPE_CHECKING:
    CreditAdminBase = admin.ModelAdmin[Credit]
    CreditFormBase = forms.ModelForm[Credit]
else:
    CreditAdminBase = admin.ModelAdmin
    CreditFormBase = forms.ModelForm

NO_AUTOFILL = {"autocomplete": "off"}  # person and character names: not kept by the browser
ROLE_ERROR = (
    "Vai trò không hợp với tác phẩm (truyện: tác giả, họa sĩ, khác; phim: đạo diễn, biên "
    "kịch, diễn viên, khác); chỉ diễn viên có nhân vật, tối đa 100 ký tự."
)


class WorkChoiceField(EntryChoiceField):
    def label_from_instance(self, obj: Any) -> str:
        kind = selectors.WORK_KIND_LABELS.get(obj.kind, "")
        return f"{super().label_from_instance(obj)} ({kind})"


class CreditForm(CreditFormBase):
    new_person_name = forms.CharField(
        max_length=NAME_MAX_LENGTH, required=False, label="hoặc tên người mới",
        widget=forms.TextInput(attrs=NO_AUTOFILL),
        help_text="Một Người sáng tác mới; riêng tư nếu tác phẩm không công khai.",
    )  # fmt: skip
    character = forms.CharField(
        max_length=CHARACTER_MAX_LENGTH, required=False, label="nhân vật",
        widget=forms.TextInput(attrs=NO_AUTOFILL),
    )  # fmt: skip
    position = forms.IntegerField(
        required=False, min_value=1, max_value=services.POSITION_MAX, label="thứ tự",
        help_text="1 là người đầu tiên. Trống: sau người cuối.",
    )  # fmt: skip

    class Meta:
        model = Credit
        fields = ["work", "person", "role", "character", "position"]
        labels = {"work": "tác phẩm", "person": "người", "role": "vai trò"}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        rank = getattr(self.instance, selectors.RANK, None)
        if rank is not None:  # the rank shown, as the service reads a position
            self.initial["position"] = rank

    def _kind(self, data: dict[str, Any]) -> str | None:
        if self.instance._state.adding:
            work = data.get("work")
            return None if work is None else str(work.kind)
        return getattr(self.instance, selectors.CREDIT_WORK_KIND, None)

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        if self.instance._state.adding and bool(data.get("person")) == bool(
            (data.get("new_person_name") or "").strip()
        ):
            raise forms.ValidationError("Chọn một người, hoặc gõ tên một người mới.")
        kind = self._kind(data)
        if kind is None or not data.get("role"):
            return data  # those fields show their own errors
        try:  # the service's rule (one place), shown as a form error
            services.check_credit(
                kind=kind, role=data["role"], character=data.get("character") or ""
            )
        except services.InvalidCredit:
            raise forms.ValidationError(ROLE_ERROR) from None
        return data


@admin.register(Credit)
class CreditAdmin(CreditAdminBase):
    form = CreditForm
    list_display = ["work_name", "person_name", "role", "character", "rank"]
    list_filter = ["role"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Credit]:
        return selectors.list_credit_rows(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Credit | None = None) -> tuple[str, ...]:
        fields = ("role", "character", "position")
        # Work and person are chosen when adding; to change them, remove and add again.
        if obj is None:
            return ("work", "person", "new_person_name", *fields)
        return ("work_name", "person_name", *fields)

    def get_readonly_fields(
        self, request: HttpRequest, obj: Credit | None = None
    ) -> tuple[str, ...]:
        return () if obj is None else ("work_name", "person_name")

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        mode = request_mode(request)
        if db_field.name == "work":
            return WorkChoiceField(queryset=selectors.list_works(mode=mode), **kwargs)
        return EntryChoiceField(queryset=selectors.list_people(mode=mode), required=False, **kwargs)

    @admin.display(description="tác phẩm")
    def work_name(self, obj: Credit) -> str:
        return getattr(obj, selectors.CREDIT_WORK_NAME, None) or "—"

    @admin.display(description="người")
    def person_name(self, obj: Credit) -> str:
        return getattr(obj, selectors.CREDIT_PERSON_NAME, None) or "—"

    @admin.display(description="thứ tự")
    def rank(self, obj: Credit) -> int | None:
        return getattr(obj, selectors.RANK, None)  # as the form and the API show it

    def save_model(self, request: HttpRequest, obj: Credit, form: Any, change: bool) -> None:
        data, mode = form.cleaned_data, request_mode(request)
        character = data.get("character") or ""
        if change:
            changes = {
                key: data[key]
                for key in form.changed_data
                if key in services.CREDIT_FIELDS and data[key] is not None
            }
            if "character" in form.changed_data:
                changes["character"] = character
            saved = services.update_credit(obj.pk, mode=mode, changes=changes)
        elif data.get("person") is not None:
            saved = services.add_credit(
                data["work"].pk,
                mode=mode,
                person_id=data["person"].pk,
                role=data["role"],
                character=character,
                position=data.get("position"),
            )
        else:
            saved = services.credit_new_person(
                data["work"].pk,
                mode=mode,
                now=vault.clock.now(),
                name=data["new_person_name"],
                role=data["role"],
                character=character,
                position=data.get("position"),
            )
        obj.pk = saved.pk

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [str(obj) for obj in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: Credit) -> None:
        services.remove_credit(obj.pk, mode=request_mode(request))

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Credit]) -> None:
        for credit in queryset:
            services.remove_credit(credit.pk, mode=request_mode(request))
