"""What every module's entry admin shares (PRIVATE-mode tool; docs/modules/people.md →
API): the primary-name field when adding, the name column, sensitivity changes, and
deleting by moving to the trash. Extracted when people made the third copy.

Other apps import `NamedEntryForm`, `EntryAdminMixin`, `EntryChoiceField` and
`SENSITIVITY_FIELDS` only
(architecture test, ADR-0005).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect

from apps.vault import services
from apps.vault.models import NAME_MAX_LENGTH, Entry
from apps.vault.selectors import PRIMARY_NAME
from shared.privacy import request_mode

if TYPE_CHECKING:
    FormBase = forms.ModelForm[Any]
    _EntryAdminBase = admin.ModelAdmin[Any]
else:
    FormBase = forms.ModelForm
    _EntryAdminBase = object

SENSITIVITY_FIELDS = ("nsfw", "sensitivity_override")
_OTHER_NAMES_HELP = "Tên khác thêm sau."


class NamedEntryForm(FormBase):
    """A module's entry form with the primary name, asked only when adding; later names
    go through the vault API. Subclasses set `Meta`."""

    name = forms.CharField(
        label="tên",
        max_length=NAME_MAX_LENGTH,
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text=f"Tên chính (tiếng Việt). {_OTHER_NAMES_HELP}",
    )

    def _set_name_example(self, example: str) -> None:
        if "name" in self.fields:
            self.fields["name"].help_text = f"Ví dụ: {example}. {_OTHER_NAMES_HELP}"

    def clean_name(self) -> str:
        name: str = self.cleaned_data.get("name", "")
        if not self.instance._state.adding:
            return name
        cleaned = name.strip()
        # The service's own name rule (one place), shown as a form error, not a 500.
        if services.normalized_if_valid(cleaned, max_length=NAME_MAX_LENGTH) is None:
            raise forms.ValidationError(services.InvalidName.public_message)
        return cleaned


class EntryChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    """Pick an entry by its primary name (`__str__` is the id only). The caller passes a
    queryset from its selectors, so only entries this mode sees are offered."""

    def label_from_instance(self, obj: Any) -> str:
        return getattr(obj, PRIMARY_NAME, None) or "—"


class EntryAdminMixin(_EntryAdminBase):
    """Mixed into a module's `ModelAdmin` before it (`class X(EntryAdminMixin, Base)`)."""

    @admin.display(description="tên")
    def primary_name(self, obj: Entry) -> str:
        return getattr(obj, PRIMARY_NAME, None) or "—"

    def change_view(
        self, request: HttpRequest, object_id: str, form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:  # fmt: skip
        try:
            return super().change_view(request, object_id, form_url, extra_context)
        except services.UnhideWaitsForHide:
            # The admin's save transaction has rolled back the entire edit.
            messages.error(request, services.UnhideWaitsForHide.public_message)
            return HttpResponseRedirect(request.path)

    def save_sensitivity(self, request: HttpRequest, obj: Entry, form: Any) -> None:
        """After an edit: NSFW and the override change only through the vault service."""
        if set(form.changed_data) & set(SENSITIVITY_FIELDS):
            data = form.cleaned_data
            services.set_sensitivity(
                obj.pk,
                mode=request_mode(request),
                override=data.get("sensitivity_override") or None,
                nsfw=data["nsfw"],
                now=services.clock.now(),
            )

    # Deleting moves to the trash (vault), never a hard delete: the trash and its purge are
    # the only ways an entry leaves, so sync records them (Phase 5).
    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        # Nothing cascades: the entries only move to the trash (restore is possible there).
        return [f"{obj} → Thùng rác" for obj in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: Entry) -> None:
        services.trash_entry(obj.pk, mode=request_mode(request), now=services.clock.now())

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        for entry in queryset:
            services.trash_entry(entry.pk, mode=request_mode(request), now=services.clock.now())
