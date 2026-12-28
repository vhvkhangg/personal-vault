"""Shared admin pieces for `WorkPart` models (chapters and episodes).

Pattern: Template Method — `WorkPartFormMixin` validates the shared part fields (title,
mark, note, summary) and `WorkPartAdminMixin` handles returning to the owning work after
save and delete, keeping the work on "Lưu và thêm mới", and stale protection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.html import format_html

from apps.vault import services
from apps.vault.admin_kit import FormModeMixin, StaleDeleteMixin, StaleFormMixin
from apps.vault.models import WorkPart
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    _FormBase = forms.ModelForm[Any]
    _AdminBase = admin.ModelAdmin[Any]
else:
    _FormBase = object
    _AdminBase = object

_DELETE_BACK_ATTR = "_pv_work_part_back_url"


def marked_part_line(place: str, part: WorkPart) -> str:
    """Format one line under 'Chương hay' / 'Tập hay': '{place} · {title}: {note}',
    omitting any empty part."""
    head = f"{place} · {part.title}" if part.title else place
    return f"{head}: {part.note}" if part.note else head


def part_changes_from_form(form: forms.ModelForm[Any], obj: WorkPart) -> dict[str, object]:
    """Changed `WorkPart` fields from a cleaned form, including an auto-marked note."""
    data = form.cleaned_data
    changes: dict[str, object] = {
        key: data[key] for key in ("title", "note", "summary") if key in form.changed_data
    }
    if "marked" in form.changed_data or data.get("marked") != obj.marked:
        changes["marked"] = bool(data.get("marked"))
    return changes


class WorkFilter(admin.SimpleListFilter):
    """Filter a work-part changelist by its owning work (linked as `?<param>=<id>`)."""

    parameter_name: str
    selected_label: ClassVar[str]
    field_id: ClassVar[str]

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        chosen = request.GET.get(self.parameter_name) or ""
        try:
            UUID(chosen)
        except ValueError:
            return []
        return [(chosen, self.selected_label)]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        try:
            work_id = UUID(self.value() or "")
        except ValueError:
            return queryset
        return queryset.filter(**{self.field_id: work_id})


class WorkPartFormMixin(_FormBase):
    """Shared validation of `title`, `marked`, `note` and `summary` on chapter/episode forms."""

    mode = PrivacyMode.PUBLIC  # set per request by `FormModeMixin.get_form` (fail-closed)
    mark_off_error: ClassVar[type[VaultError]] = services.MarkOffWithNote

    def clean_part_fields(self, data: dict[str, Any]) -> None:
        adding = self.instance._state.adding
        part_changes: dict[str, object] = {}
        for field in ("title", "note", "summary"):
            if field in data:
                part_changes[field] = data[field]
        if adding:
            if data.get("marked"):
                part_changes["marked"] = True
        elif "marked" in self.changed_data:
            part_changes["marked"] = bool(data.get("marked"))

        try:
            cleaned_part = services.clean_part(
                part_changes,
                current=None if adding else self.instance,
                mark_off_error=self.mark_off_error,
            )
        except services.PartTitleTooLong as error:
            self.add_error("title", error.public_message)
        except self.mark_off_error as error:
            self.add_error("marked", error.public_message)
        except services.InvalidPartValue as error:
            raise forms.ValidationError(error.public_message) from None
        else:
            for key, value in cleaned_part.items():
                data[key] = value

    def _post_clean(self) -> None:
        if self.errors:
            return
        super()._post_clean()  # type: ignore[misc]  # django-stubs omits BaseModelForm._post_clean


class WorkPartAdminMixin(StaleDeleteMixin, StaleFormMixin, FormModeMixin, _AdminBase):
    """Shared admin behaviour for `WorkPart` models: stale protection, returning to the
    owning work after save and delete, and keeping the work on 'Lưu và thêm mới'."""

    work_field: ClassVar[str]
    work_change_url_name: ClassVar[str]
    part_add_url_name: ClassVar[str]
    work_name_attr: ClassVar[str]

    def work_id_of(self, obj: Any) -> UUID:
        return cast(UUID, getattr(obj, f"{self.work_field}_id"))

    def work_change_url(self, work_id: UUID) -> str:
        return reverse(self.work_change_url_name, args=[work_id])

    def work_change_url_of(self, obj: Any) -> str:
        return self.work_change_url(self.work_id_of(obj))

    def work_name(self, obj: Any) -> str:
        return getattr(obj, self.work_name_attr, None) or "—"

    def work_link_html(self, obj: Any) -> SafeString:
        return format_html(
            '<a href="{}">{}</a>',
            self.work_change_url_of(obj),
            self.work_name(obj),
        )

    def after_save_redirect(
        self, request: HttpRequest, obj: Any, response: HttpResponse
    ) -> HttpResponse:
        work_id = self.work_id_of(obj)
        if "_addanother" in request.POST:
            return HttpResponseRedirect(
                reverse(self.part_add_url_name) + f"?{self.work_field}={work_id}"
            )
        if "_continue" in request.POST or "_popup" in request.POST:
            return response
        return HttpResponseRedirect(self.work_change_url_of(obj))

    def response_add(
        self, request: HttpRequest, obj: Any, post_url_continue: str | None = None
    ) -> HttpResponse:
        return self.after_save_redirect(
            request, obj, super().response_add(request, obj, post_url_continue)
        )

    def response_change(self, request: HttpRequest, obj: Any) -> HttpResponse:
        return self.after_save_redirect(request, obj, super().response_change(request, obj))

    def describe_part(self, part: Any) -> str:
        raise NotImplementedError

    def remove_part(self, part_id: UUID, *, mode: PrivacyMode) -> None:
        raise NotImplementedError

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [self.describe_part(part) for part in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: Any) -> None:
        setattr(request, _DELETE_BACK_ATTR, self.work_change_url_of(obj))
        self.remove_part(obj.pk, mode=request_mode(request))

    def response_delete(self, request: HttpRequest, obj_display: str, obj_id: Any) -> HttpResponse:
        response = super().response_delete(request, obj_display, obj_id)
        if "_popup" in request.POST:
            return response
        target: str = getattr(request, _DELETE_BACK_ATTR)
        return HttpResponseRedirect(target)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        mode = request_mode(request)
        for part in queryset:
            self.remove_part(part.pk, mode=mode)
