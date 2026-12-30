"""Admin pages for work stages (`WorkArcAdmin`) and the shared 'Giai đoạn' section on work
pages (`ArcsAdminMixin`, docs/modules/work-parts.md → Admin).

Reuses `WorkFilter` and `WorkPartAdminMixin` from `vault/admin_parts.py`. Every read uses
`request_mode(request)` through `vault.selectors`; every write goes through `vault.services`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from apps.vault import selectors, services
from apps.vault.admin_kit import EntryKindChoiceField
from apps.vault.admin_parts import WorkFilter, WorkPartAdminMixin
from apps.vault.models import ARC_NAME_HELP, ARC_NAME_MESSAGE, Entry, WorkArc
from shared.privacy import PrivacyMode, request_mode
from shared.work_place import WorkRange, show_range_end

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    _ArcsAdminMixinBase = admin.ModelAdmin[Any]
    _WorkArcAdminBase = admin.ModelAdmin[WorkArc]
    _WorkArcFormBase = forms.ModelForm[WorkArc]
else:
    _ArcsAdminMixinBase = object
    _WorkArcAdminBase = admin.ModelAdmin
    _WorkArcFormBase = forms.ModelForm

ARCS_ATTR = "pv_arcs"  # set by `get_object`, read by `arcs`
_NO_AUTOFILL = {"autocomplete": "off"}
_DEFAULT_RANGE_HELP = (
    "Ví dụ: 40, Quyển 3 chương 2, Quyển 3 (truyện) hoặc Mùa 1 tập 4, Mùa 1 (phim). "
    "Để trống nếu không rõ."
)


class ArcsAdminMixin(_ArcsAdminMixinBase):
    """Read-only 'Giai đoạn' list and add/view links on a story or film change page."""

    @admin.display(description="Giai đoạn")
    def arcs(self, obj: Entry) -> SafeString:
        items: list[WorkArc] = getattr(obj, ARCS_ATTR, [])
        lines = (
            (
                reverse("admin:vault_workarc_change", args=[arc.pk]),
                selectors.arc_line(arc),
            )
            for arc in items
        )
        listed = format_html_join("", '<p><a href="{}">{}</a></p>', lines) or format_html(
            "<p>{}</p>", "—"
        )
        view_url = reverse("admin:vault_workarc_changelist") + f"?entry={obj.pk}"
        add_url = reverse("admin:vault_workarc_add") + f"?entry={obj.pk}"
        return format_html(
            '{}<p><a href="{}">Xem</a> · <a href="{}">Thêm giai đoạn</a></p>',
            listed,
            view_url,
            add_url,
        )

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Any:
        obj = super().get_object(request, object_id, from_field)
        if obj is not None:
            setattr(obj, ARCS_ATTR, selectors.list_arcs(obj.pk, mode=request_mode(request)))
        return obj

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        fields = list(super().get_readonly_fields(request, obj))
        if "arcs" not in fields:
            fields.append("arcs")
        return fields


class WorkEntryFilter(WorkFilter):
    """Stages of one work (the work page links here with `?entry=<id>`)."""

    title = "tác phẩm"
    parameter_name = "entry"
    selected_label = "Tác phẩm đang chọn"
    field_id = "entry_id"


class WorkArcForm(_WorkArcFormBase):
    """Add or edit one stage with typed 'Từ' and 'Đến' and the owning work's own help text."""

    mode = PrivacyMode.PUBLIC  # set per request by `FormModeMixin.get_form` (fail-closed)

    name = forms.CharField(
        label="Tên giai đoạn",
        help_text=ARC_NAME_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
        error_messages={"required": ARC_NAME_MESSAGE},
    )
    first_text = forms.CharField(
        label="Từ",
        required=False,
        help_text=_DEFAULT_RANGE_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )
    last_text = forms.CharField(
        label="Đến",
        required=False,
        help_text=_DEFAULT_RANGE_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )

    class Meta:
        model = WorkArc
        fields = ("entry", "name", "summary")
        widgets: ClassVar[dict[str, Any]] = {
            "summary": forms.Textarea(attrs={"rows": 5, **_NO_AUTOFILL}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        entry = self._visible_work()
        if entry is not None:
            style = selectors.arc_style_of(entry.kind)
            self.fields["first_text"].help_text = style.range_help
            self.fields["last_text"].help_text = style.range_help
            if not self.instance._state.adding:
                work_range = self.instance.work_range
                if work_range is not None:
                    self.initial["first_text"] = show_range_end(work_range.first, style=style)
                    self.initial["last_text"] = show_range_end(work_range.last, style=style)

    def _visible_work(self) -> Entry | None:
        """Resolve the owning work in `self.mode` (hidden or missing answers None alike)."""
        if not self.instance._state.adding:
            return self.instance.entry
        raw = self.data.get("entry") if self.is_bound else self.initial.get("entry")
        if not raw:
            return None
        try:
            entry_id = raw if isinstance(raw, UUID) else UUID(str(raw))
        except ValueError:
            return None
        return selectors.list_works(mode=self.mode).filter(pk=entry_id).first()

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        adding = self.instance._state.adding

        cleaned_name: str | None = None
        if "name" in data:
            try:
                cleaned_name, _ = services.clean_arc_name(data["name"])
            except services.InvalidArcName as error:
                self.add_error("name", error.public_message)
            else:
                data["name"] = cleaned_name

        entry: Entry | None = data.get("entry") if adding else self.instance.entry
        if entry is not None:
            if cleaned_name is not None:
                try:
                    services.check_arc_unique(
                        entry.pk,
                        mode=self.mode,
                        name=cleaned_name,
                        exclude=None if adding else self.instance.pk,
                    )
                except services.DuplicateArc as error:
                    self.add_error("name", error.public_message)

            first_text = data.get("first_text") or ""
            last_text = data.get("last_text") or ""
            try:
                data["work_range"] = services.parse_arc_range(
                    entry.kind, first_text=first_text, last_text=last_text
                )
            except services.InvalidArcRange as error:
                self.add_error(None, error.public_message)
        return data

    def _post_clean(self) -> None:
        if self.errors:
            return
        super()._post_clean()  # type: ignore[misc]  # django-stubs omits BaseModelForm._post_clean


class WorkArcAdmin(WorkPartAdminMixin, _WorkArcAdminBase):
    """Add, change and delete stages; saves and deletes return to the owning story or film."""

    form = WorkArcForm
    work_field = "entry"
    part_add_url_name = "admin:vault_workarc_add"
    work_name_attr = selectors.ARC_ENTRY_NAME
    list_display = ("work_name_display", "name", "range_display")
    list_filter = (WorkEntryFilter,)

    def work_change_url_of(self, obj: WorkArc) -> str:
        app_label, model_name = obj.entry.kind.split(".", 1)
        return reverse(f"admin:{app_label}_{model_name}_change", args=[obj.entry_id])

    def get_queryset(self, request: HttpRequest) -> QuerySet[WorkArc]:
        return selectors.list_arc_rows(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: WorkArc | None = None) -> tuple[str, ...]:
        common = ("name", "first_text", "last_text", "summary")
        return ("entry", *common) if obj is None else ("work_link", *common)

    def get_readonly_fields(
        self, request: HttpRequest, obj: WorkArc | None = None
    ) -> tuple[str, ...]:
        return () if obj is None else ("work_link",)

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        if db_field.name == "entry":
            works = selectors.list_works(mode=request_mode(request))
            return cast(
                EntryKindChoiceField,
                db_field.formfield(form_class=EntryKindChoiceField, queryset=works, **kwargs),
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)  # type: ignore[return-value]  # django-stubs returns Optional

    @admin.display(description="tác phẩm")
    def work_name_display(self, obj: WorkArc) -> str:
        return self.work_name(obj)

    @admin.display(description="khoảng")
    def range_display(self, obj: WorkArc) -> str:
        return selectors.arc_range_text(obj) or "—"

    def record_name(self, obj: WorkArc) -> str:
        return obj.name

    @admin.display(description="tác phẩm")
    def work_link(self, obj: WorkArc) -> SafeString:
        return self.work_link_html(obj)

    def save_model(self, request: HttpRequest, obj: WorkArc, form: Any, change: bool) -> None:
        data, mode = form.cleaned_data, request_mode(request)
        work_range: WorkRange | None = data["work_range"]
        if change:
            changes: dict[str, object] = {}
            if "name" in form.changed_data:
                changes["name"] = data["name"]
            if "summary" in form.changed_data:
                changes["summary"] = data["summary"]
            if "first_text" in form.changed_data or "last_text" in form.changed_data:
                changes["first"] = None if work_range is None else work_range.first
                changes["last"] = None if work_range is None else work_range.last
            saved = services.update_arc(obj.pk, mode=mode, changes=changes)
        else:
            saved = services.add_arc(
                data["entry"].pk,
                mode=mode,
                name=data["name"],
                first=None if work_range is None else work_range.first,
                last=None if work_range is None else work_range.last,
                summary=data.get("summary", ""),
            )
        obj.pk = saved.pk
        obj.entry_id = saved.entry_id
        obj.entry = saved.entry

    def describe_part(self, arc: WorkArc) -> str:
        return f"{self.work_name(arc)} · {selectors.arc_line(arc)}"

    def remove_part(self, part_id: UUID, *, mode: PrivacyMode) -> None:
        services.remove_arc(part_id, mode=mode)
