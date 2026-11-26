"""Story admin (PRIVATE-mode tool). Every write goes through `fiction.services`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin
from django.http import HttpRequest

from apps.fiction import services
from apps.fiction.models import Fiction
from apps.vault import services as vault
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage
from shared.privacy import request_mode

if TYPE_CHECKING:
    FormBase = forms.ModelForm[Fiction]
    AdminBase = admin.ModelAdmin[Fiction]
else:
    FormBase = forms.ModelForm
    AdminBase = admin.ModelAdmin

WORK_FORM_FIELDS = [
    "format", "chapter_count", "country", "original_language", "year", "release_status",
    "status", "progress", "creators_text", "review",
]  # fmt: skip


class FictionForm(FormBase):
    # The primary name, asked only when adding (names are edited through the vault).
    name = forms.CharField(
        max_length=NAME_MAX_LENGTH,
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )

    class Meta:
        model = Fiction
        fields = WORK_FORM_FIELDS

    def clean_name(self) -> str:
        name: str = self.cleaned_data.get("name", "")
        if self.instance._state.adding and not name.strip():
            raise forms.ValidationError("Truyện cần có tên.")
        return name


@admin.register(Fiction)
class FictionAdmin(AdminBase):
    form = FictionForm
    list_display = ["primary_name", "format", "status", "year"]
    list_filter = ["format", "status"]

    @admin.display(description="tên")
    def primary_name(self, obj: Fiction) -> str:
        name = obj.names.filter(is_primary=True).values_list("text", flat=True).first()
        return name or "—"

    def get_fields(self, request: HttpRequest, obj: Fiction | None = None) -> tuple[str, ...]:
        return ("name", *WORK_FORM_FIELDS) if obj is None else tuple(WORK_FORM_FIELDS)

    def save_model(self, request: HttpRequest, obj: Fiction, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        refs = {
            "country": data["country"].pk if data.get("country") else None,
            "original_language": data["original_language"].pk
            if data.get("original_language")
            else None,
        }
        if change:
            changed = {key: data[key] for key in form.changed_data if key in WORK_FORM_FIELDS}
            changed.update({k: v for k, v in refs.items() if k in form.changed_data})
            saved = services.update_fiction(obj.pk, mode=mode, now=now, changes=changed)
        else:
            saved = services.create_fiction(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                format=data["format"],
                chapter_count=data.get("chapter_count"),
                work=vault.WorkData(
                    country_id=refs["country"],
                    original_language_id=refs["original_language"],
                    year=data.get("year"),
                    release_status=data.get("release_status") or None,
                    status=data.get("status") or None,
                    progress=data.get("progress", ""),
                    creators_text=data.get("creators_text", ""),
                    review=data.get("review", ""),
                ),
            )
        obj.pk = saved.pk
