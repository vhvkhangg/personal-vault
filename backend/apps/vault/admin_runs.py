"""Shared admin mixins for reading/watching runs and `WorkRunAdmin`
(docs/modules/vault.md → Reading and watching runs).

Every read uses `request_mode(request)` through `vault.selectors`; every write goes
through `vault.services` (AGENTS.md hard rule 4).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID

from django import forms
from django.apps import apps as django_apps
from django.contrib import admin
from django.contrib.admin.options import ActionLocation
from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from apps.vault import selectors, services
from apps.vault.admin_kit import FormModeMixin, StaleDeleteMixin, StaleFormMixin
from apps.vault.models import RUN_DATE_HELP, Entry, RunStatus, WorkRun
from shared import partial_date
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    _RunsAdminBase = admin.ModelAdmin[Any]
    _WorkRunAdminBase = admin.ModelAdmin[WorkRun]
    _WorkRunFormBase = forms.ModelForm[WorkRun]
else:
    _RunsAdminBase = object
    _WorkRunAdminBase = admin.ModelAdmin
    _WorkRunFormBase = forms.ModelForm

RUNS_ATTR = "pv_runs"  # set by `get_object`, read by `runs`
RUN_NOTE_MAX = 100
NEW_RUN_FIELDS = ("new_run_status", "new_run_started", "new_run_ended", "new_run_note")
_NO_AUTOFILL = {"autocomplete": "off"}
_RUN_ADDED_ATTR = "_pv_run_added"
_DELETE_BACK_ATTR = "_pv_work_change_url"


def _clean_run_fields(
    form: forms.BaseForm,
    data: dict[str, Any],
    *,
    status_field: str,
    started_field: str,
    ended_field: str,
    note_field: str,
    entry_id: UUID | None,
    mode: PrivacyMode,
    exclude: UUID | None = None,
) -> services.RunData | None:
    """Apply the run service rules and place each error beside the field it concerns."""
    status = (data.get(status_field) or "").strip()
    started = (data.get(started_field) or "").strip()
    ended = (data.get(ended_field) or "").strip()
    note = (data.get(note_field) or "").strip()
    now = services.clock.now()
    bad_date = False
    for field_name, sample in (
        (started_field, services.RunData(RunStatus.DONE, started_on=started)),
        (ended_field, services.RunData(RunStatus.DONE, ended_on=ended)),
    ):
        if field_name not in data:
            continue
        try:
            services.check_run(sample, now=now)
        except services.InvalidRunDate as error:
            form.add_error(field_name, error.public_message)
            bad_date = True
    if not status:
        if status_field in data:
            form.add_error(status_field, services.InvalidRun.public_message)
        return None
    if bad_date:
        return None
    try:
        checked = services.check_run(
            services.RunData(status=status, started_on=started, ended_on=ended, note=note),
            now=now,
        )
    except (services.OpenRunHasEnd, services.RunDatesReversed) as error:
        form.add_error(ended_field, error.public_message)
        return None
    except services.InvalidRun as error:
        form.add_error(status_field, error.public_message)
        return None
    if checked.status == RunStatus.IN_PROGRESS and entry_id is not None:
        try:
            services.check_open_run(entry_id, mode=mode, exclude=exclude)
        except services.SecondOpenRun as error:
            form.add_error(status_field, error.public_message)
            return None
    return checked


class RunFormMixin(forms.Form):
    """Fields for adding one run on a work form; the module supplies `run_status_labels`."""

    run_status_labels: ClassVar[Mapping[str, str]] = dict(RunStatus.choices)

    new_run_status = forms.ChoiceField(
        label="Kết quả",
        required=False,
        choices=[("", "---------"), *RunStatus.choices],
        widget=forms.Select(attrs=_NO_AUTOFILL),
    )
    new_run_started = forms.CharField(
        label="Bắt đầu",
        required=False,
        help_text=RUN_DATE_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )
    new_run_ended = forms.CharField(
        label="Kết thúc",
        required=False,
        help_text=RUN_DATE_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )
    new_run_note = forms.CharField(
        label="Ghi chú",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, **_NO_AUTOFILL}),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields.get("new_run_status")
        if isinstance(field, forms.ChoiceField):
            field.choices = [
                ("", "---------"),
                *((value, self.run_status_labels[value]) for value in RunStatus.values),
            ]

    def new_run(self) -> services.RunData | None:
        data = self.cleaned_data
        status = (data.get("new_run_status") or "").strip()
        started = (data.get("new_run_started") or "").strip()
        ended = (data.get("new_run_ended") or "").strip()
        note = (data.get("new_run_note") or "").strip()
        if not any((status, started, ended, note)):
            return None
        return services.RunData(status=status, started_on=started, ended_on=ended, note=note)

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        if self.new_run() is not None:
            instance = getattr(self, "instance", None)
            entry_id = None if instance is None or instance._state.adding else instance.pk
            mode = getattr(self, "mode", PrivacyMode.PUBLIC)
            _clean_run_fields(
                self,
                data,
                status_field="new_run_status",
                started_field="new_run_started",
                ended_field="new_run_ended",
                note_field="new_run_note",
                entry_id=entry_id,
                mode=mode,
            )
        return data


class RunsAdminMixin(_RunsAdminBase):
    """Mixed before `EntryAdminMixin`: read-only run list and a last fieldset to add one."""

    runs_label: ClassVar[str] = "Các lần đọc/xem"
    new_run_heading: ClassVar[str] = "Thêm một lần đọc/xem"
    run_status_labels: ClassVar[Mapping[str, str]] = dict(RunStatus.choices)
    runs: ClassVar[Any]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)

        @admin.display(description=cls.runs_label)
        def runs(self: RunsAdminMixin, obj: Entry) -> SafeString | str:
            return self._render_runs(obj)

        cls.runs = runs

    def _render_runs(self, obj: Entry) -> SafeString | str:
        items = getattr(obj, RUNS_ATTR, ())
        if not items:
            return "—"
        lines = (
            (
                reverse("admin:vault_workrun_change", args=[run.pk]),
                selectors.run_text(
                    number, run, labels=self.run_status_labels, note_max=RUN_NOTE_MAX
                ),
            )
            for number, run in enumerate(items, start=1)
        )
        return format_html_join("", '<p><a href="{}">{}</a></p>', lines)

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Any:
        obj = super().get_object(request, object_id, from_field)
        if obj is not None:
            setattr(obj, RUNS_ATTR, selectors.list_runs(obj.pk, mode=request_mode(request)))
        return obj

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        fields = list(super().get_readonly_fields(request, obj))
        if "runs" not in fields:
            fields.append("runs")
        return fields

    def get_fieldsets(self, request: HttpRequest, obj: Any = None) -> Any:
        # `EntryAdminMixin` appends the NSFW box to the last fieldset of `super()`; placing the
        # new-run fieldset after it keeps the NSFW box in the work's own first fieldset.
        fieldsets = list(super().get_fieldsets(request, obj))
        fieldsets.append((self.new_run_heading, {"fields": NEW_RUN_FIELDS}))
        return fieldsets

    def save_new_run(self, request: HttpRequest, obj: Entry, form: Any) -> None:
        run = form.new_run()
        if run is not None:
            services.add_run(obj.pk, mode=request_mode(request), now=services.clock.now(), run=run)
            setattr(request, _RUN_ADDED_ATTR, True)

    def _after_run_added(
        self, request: HttpRequest, obj: Entry, response: HttpResponse
    ) -> HttpResponse:
        if not getattr(request, _RUN_ADDED_ATTR, False):
            return response
        if any(key in request.POST for key in ("_continue", "_addanother", "_popup")):
            return response
        opts = obj._meta
        return HttpResponseRedirect(
            reverse(f"admin:{opts.app_label}_{opts.model_name}_change", args=[obj.pk])
        )

    def response_add(
        self, request: HttpRequest, obj: Any, post_url_continue: str | None = None
    ) -> HttpResponse:
        response = super().response_add(request, obj, post_url_continue)
        return self._after_run_added(request, obj, response)

    def response_change(self, request: HttpRequest, obj: Any) -> HttpResponse:
        response = super().response_change(request, obj)
        return self._after_run_added(request, obj, response)


class WorkRunForm(_WorkRunFormBase):
    """Edit one run with owner-formatted dates; validates all four fields together."""

    mode = PrivacyMode.PUBLIC  # set per request by `FormModeMixin.get_form` (fail-closed)
    status_labels: ClassVar[Mapping[str, str]] = dict(RunStatus.choices)

    started_on = forms.CharField(
        label="Bắt đầu",
        required=False,
        help_text=RUN_DATE_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )
    ended_on = forms.CharField(
        label="Kết thúc",
        required=False,
        help_text=RUN_DATE_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )

    class Meta:
        model = WorkRun
        fields = ("status", "started_on", "ended_on", "note")
        widgets: ClassVar[dict[str, Any]] = {
            "status": forms.Select(attrs=_NO_AUTOFILL),
            "note": forms.Textarea(attrs={"rows": 4, **_NO_AUTOFILL}),
        }
        error_messages: ClassVar[dict[str, dict[str, str]]] = {
            "status": {"required": services.InvalidRun.public_message},
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        status_field = self.fields.get("status")
        if isinstance(status_field, forms.ChoiceField):
            status_field.choices = [
                ("", "---------"),
                *((value, self.status_labels[value]) for value in RunStatus.values),
            ]
        if self.instance.pk:
            self.initial["started_on"] = partial_date.show(self.instance.started_on)
            self.initial["ended_on"] = partial_date.show(self.instance.ended_on)

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        checked = _clean_run_fields(
            self,
            data,
            status_field="status",
            started_field="started_on",
            ended_field="ended_on",
            note_field="note",
            entry_id=self.instance.entry_id,
            mode=self.mode,
            exclude=self.instance.pk,
        )
        if checked is not None:
            # Store short ISO dates so the model's `PartialDateField` validator accepts them.
            data["started_on"] = checked.started_on or ""
            data["ended_on"] = checked.ended_on or ""
            data["note"] = checked.note or ""
        return data

    def _post_clean(self) -> None:
        if self.errors:
            return
        super()._post_clean()  # type: ignore[misc]  # django-stubs omits BaseModelForm._post_clean


class WorkRunAdmin(StaleDeleteMixin, StaleFormMixin, FormModeMixin, _WorkRunAdminBase):
    """Fix or remove a run; new ones are added on the story or film page."""

    form = WorkRunForm
    list_display = ("entry_name", "status", "started_display", "ended_display")
    list_filter = ("status",)
    readonly_fields = ("work_link",)
    fields = ("work_link", "status", "started_on", "ended_on", "note")

    def stale_token_rows(self, request: HttpRequest, obj: WorkRun) -> Iterable[Model]:
        return (obj.entry,)

    def get_queryset(self, request: HttpRequest) -> QuerySet[WorkRun]:
        return selectors.list_run_rows(mode=request_mode(request))

    def get_actions(
        self, request: HttpRequest, action_location: ActionLocation = ActionLocation.CHANGE_LIST
    ) -> dict[str, Any]:
        actions = super().get_actions(request, action_location)
        actions.pop("delete_selected", None)
        return actions

    def _labels_for(self, entry: Entry) -> Mapping[str, str]:
        model = django_apps.get_model(entry.kind)
        work_admin = self.admin_site.get_model_admin(model)
        if isinstance(work_admin, RunsAdminMixin):
            return work_admin.run_status_labels
        return dict(RunStatus.choices)

    def get_form(
        self, request: HttpRequest, obj: WorkRun | None = None, change: bool = False, **kwargs: Any
    ) -> Any:
        form: Any = super().get_form(request, obj, change=change, **kwargs)
        if obj is not None:
            form.status_labels = self._labels_for(obj.entry)
        return form

    @admin.display(description="mục")
    def entry_name(self, obj: WorkRun) -> str:
        return getattr(obj, selectors.RUN_ENTRY_NAME, None) or "—"

    @admin.display(description="mục")
    def work_link(self, obj: WorkRun) -> SafeString:
        return format_html(
            '<a href="{}">{}</a>', self._work_change_url(obj.entry), self.entry_name(obj)
        )

    @admin.display(description="bắt đầu", ordering="started_on")
    def started_display(self, obj: WorkRun) -> str:
        return partial_date.show(obj.started_on) or "—"

    @admin.display(description="kết thúc", ordering="ended_on")
    def ended_display(self, obj: WorkRun) -> str:
        return partial_date.show(obj.ended_on) or "—"

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @staticmethod
    def _work_change_url(entry: Entry) -> str:
        app_label, model_name = entry.kind.split(".", 1)
        return reverse(f"admin:{app_label}_{model_name}_change", args=[entry.pk])

    def save_model(self, request: HttpRequest, obj: WorkRun, form: Any, change: bool) -> None:
        changes = {key: form.cleaned_data[key] for key in services.RUN_FIELDS}
        services.update_run(
            obj.pk, mode=request_mode(request), now=services.clock.now(), changes=changes
        )

    def response_change(self, request: HttpRequest, obj: WorkRun) -> HttpResponse:
        response = super().response_change(request, obj)
        if "_continue" in request.POST or "_popup" in request.POST:
            return response
        return HttpResponseRedirect(self._work_change_url(obj.entry))

    def _describe_run(self, run: WorkRun) -> str:
        text = selectors.run_text(1, run, labels=self._labels_for(run.entry))
        return f"{self.entry_name(run)} · {text.removeprefix('Lần 1: ')}"

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [self._describe_run(run) for run in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: WorkRun) -> None:
        setattr(request, _DELETE_BACK_ATTR, self._work_change_url(obj.entry))
        services.remove_run(obj.pk, mode=request_mode(request), now=services.clock.now())

    def response_delete(self, request: HttpRequest, obj_display: str, obj_id: Any) -> HttpResponse:
        response = super().response_delete(request, obj_display, obj_id)
        if "_popup" in request.POST:
            return response
        target: str = getattr(request, _DELETE_BACK_ATTR)
        return HttpResponseRedirect(target)
