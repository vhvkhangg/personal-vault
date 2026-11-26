"""Story admin (PRIVATE-mode tool). Every write goes through the services: fiction's own
for the story's fields, vault's for sensitivity and the trash (CLAUDE.md hard rule 4)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from apps.fiction import selectors, services
from apps.fiction.models import STATUS_LABELS, Fiction
from apps.vault import services as vault
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage
from apps.vault.selectors import PRIMARY_NAME
from shared.privacy import request_mode

if TYPE_CHECKING:
    FormBase = forms.ModelForm[Fiction]
    AdminBase = admin.ModelAdmin[Fiction]
else:
    FormBase = forms.ModelForm
    AdminBase = admin.ModelAdmin

STORY_FIELDS = ("format", "chapter_count")
SENSITIVITY_FIELDS = ("nsfw", "sensitivity_override")
WORK_FIELDS = (
    "status", "progress", "release_status", "year", "country", "original_language",
    "creators_text", "review",
)  # fmt: skip
FORM_FIELDS = [*STORY_FIELDS, *WORK_FIELDS, *SENSITIVITY_FIELDS]


class StatusFilter(admin.SimpleListFilter):
    """The status filter with this module's labels ("đọc")."""

    title = "trạng thái"
    parameter_name = "status"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return list(STATUS_LABELS.items())

    def queryset(self, request: HttpRequest, queryset: QuerySet[Fiction]) -> QuerySet[Fiction]:
        value = self.value()
        return queryset.filter(status=value) if value else queryset


class FictionForm(FormBase):
    # The primary name, asked only when adding; later names go through the vault API.
    name = forms.CharField(
        max_length=NAME_MAX_LENGTH,
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text="Tên chính (tiếng Việt). Tên khác thêm sau.",
    )
    status = forms.ChoiceField(
        choices=[("", "---------"), *STATUS_LABELS.items()], required=False, label="trạng thái"
    )

    class Meta:
        model = Fiction
        fields = FORM_FIELDS

    def clean_name(self) -> str:
        name: str = self.cleaned_data.get("name", "")
        if not self.instance._state.adding:
            return name
        cleaned = name.strip()
        # The service's own name rule (one place), shown as a form error, not a 500.
        if vault.normalized_if_valid(cleaned, max_length=NAME_MAX_LENGTH) is None:
            raise forms.ValidationError("Tên cần có chữ hoặc số.")
        return cleaned


@admin.register(Fiction)
class FictionAdmin(AdminBase):
    form = FictionForm
    list_display = ["primary_name", "format", "status_label", "year"]
    list_filter = ["format", StatusFilter]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Fiction]:
        # Live stories with their primary name in one query; trashed ones are in the trash.
        return selectors.list_fiction(mode=request_mode(request))

    @admin.display(description="trạng thái", ordering="status")
    def status_label(self, obj: Fiction) -> str:
        return STATUS_LABELS.get(obj.status, "—")

    @admin.display(description="tên")
    def primary_name(self, obj: Fiction) -> str:
        return getattr(obj, PRIMARY_NAME, None) or "—"

    def get_fields(self, request: HttpRequest, obj: Fiction | None = None) -> tuple[str, ...]:
        return ("name", *FORM_FIELDS) if obj is None else tuple(FORM_FIELDS)

    def save_model(self, request: HttpRequest, obj: Fiction, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {key: data.get(key) for key in (*STORY_FIELDS, *WORK_FIELDS)}
        for key in ("country", "original_language"):  # the services take ids
            values[key] = values[key].pk if values[key] is not None else None
        if change:
            changes = {key: values[key] for key in form.changed_data if key in values}
            saved = services.update_fiction(obj.pk, mode=mode, now=now, changes=changes)
            if set(form.changed_data) & set(SENSITIVITY_FIELDS):
                vault.set_sensitivity(
                    obj.pk,
                    mode=mode,
                    override=data.get("sensitivity_override") or None,
                    nsfw=data["nsfw"],
                    now=now,
                )
        else:
            saved = services.create_fiction(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                format=values["format"],
                chapter_count=values["chapter_count"],
                nsfw=data["nsfw"],
                sensitivity_override=data.get("sensitivity_override") or None,
                work=vault.WorkData(
                    country_id=values["country"],
                    original_language_id=values["original_language"],
                    year=values["year"],
                    release_status=values["release_status"] or None,
                    status=values["status"] or None,
                    progress=values["progress"],
                    creators_text=values["creators_text"],
                    review=values["review"],
                ),
            )
        obj.pk = saved.pk

    # Deleting moves to the trash (vault), never a hard delete: the trash and its purge are
    # the only ways an entry leaves, so sync records them (Phase 5).
    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        # Nothing cascades: the stories only move to the trash (restore is possible there).
        return [f"{obj} → Thùng rác" for obj in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: Fiction) -> None:
        vault.trash_entry(obj.pk, mode=request_mode(request), now=vault.clock.now())

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Fiction]) -> None:
        for story in queryset:
            vault.trash_entry(story.pk, mode=request_mode(request), now=vault.clock.now())
