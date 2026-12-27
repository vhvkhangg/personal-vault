"""Story admin. Every write goes through the services: fiction's own for the story's
fields, vault's for the NSFW mark and the trash (AGENTS.md hard rule 4)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from apps.fiction import selectors, services
from apps.fiction.models import STATUS_LABELS, Fiction
from apps.people import selectors as selectors_people
from apps.vault import services as vault
from apps.vault.admin_kit import EntryAdminMixin, NamedEntryForm
from apps.vault.admin_runs import RunFormMixin, RunsAdminMixin
from apps.vault.models import WORK_FIELD_ORDER, NameLanguage
from shared.privacy import request_mode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    AdminBase = admin.ModelAdmin[Fiction]
else:
    AdminBase = admin.ModelAdmin

STORY_FIELDS = ("format", "chapter_count", "progress")
_AFTER_STATUS = WORK_FIELD_ORDER.index("status") + 1
# Keep "Tiến độ" right after "Trạng thái" (docs/modules/fiction.md → Models).
FORM_FIELDS = [
    "format",
    "chapter_count",
    *WORK_FIELD_ORDER[:_AFTER_STATUS],
    "progress",
    *WORK_FIELD_ORDER[_AFTER_STATUS:],
]
CREDITS_ATTR = "pv_credits"  # set by `get_object`, read by `credits`


class StatusFilter(admin.SimpleListFilter):
    """The status filter with this module's labels ("đọc")."""

    title = "trạng thái"
    parameter_name = "status"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return list(STATUS_LABELS.items())

    def queryset(self, request: HttpRequest, queryset: QuerySet[Fiction]) -> QuerySet[Fiction]:
        value = self.value()
        return queryset.filter(status=value) if value else queryset


class FictionForm(RunFormMixin, NamedEntryForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Hành trình phương Bắc")

    status = forms.ChoiceField(
        choices=[("", "---------"), *STATUS_LABELS.items()], required=False, label="trạng thái"
    )

    class Meta:
        model = Fiction
        fields = FORM_FIELDS


@admin.register(Fiction)
class FictionAdmin(RunsAdminMixin, EntryAdminMixin, AdminBase):
    form = FictionForm
    list_display = ["primary_name", "format", "status_label", "year"]
    list_filter = ["format", StatusFilter]
    readonly_fields = ["credits", "adaptations"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Fiction]:
        # Live stories with their primary name in one query; trashed ones are in the trash.
        return selectors.list_fiction(mode=request_mode(request))

    @admin.display(description="trạng thái", ordering="status")
    def status_label(self, obj: Fiction) -> str:
        return STATUS_LABELS.get(obj.status, "—")

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Fiction | None:
        story: Fiction | None = super().get_object(request, object_id, from_field)
        if story is not None:  # read here, where the request (and so the mode) is known
            credits = selectors_people.list_credits(story.pk, mode=request_mode(request))
            setattr(story, CREDITS_ATTR, credits)
        return story

    @admin.display(description="người tham gia")
    def credits(self, obj: Fiction) -> SafeString:
        lines = (
            (selectors_people.ROLE_LABELS.get(c.role, c.role), c.person.name,
             f" ({c.character})" if c.character else "")
            for c in getattr(obj, CREDITS_ATTR, ())
        )  # fmt: skip
        add = reverse("admin:people_credit_add") + f"?work={obj.pk}"
        listed = format_html_join("", "<p>{}: {}{}</p>", lines)
        return format_html('{}<p><a href="{}">Thêm người tham gia</a></p>', listed, add)

    @admin.display(description="phim chuyển thể")
    def adaptations(self, obj: Fiction) -> SafeString:
        # A link to the film list filtered by this story: the film app's URL name, no import.
        films = reverse("admin:film_film_changelist") + f"?source={obj.pk}"
        return format_html('<a href="{}">Các phim chuyển thể từ truyện này</a>', films)

    def get_fields(self, request: HttpRequest, obj: Fiction | None = None) -> tuple[str, ...]:
        if obj is None:
            return ("name", *FORM_FIELDS)
        return (*FORM_FIELDS, "runs", "credits", "adaptations")

    def save_model(self, request: HttpRequest, obj: Fiction, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {key: data.get(key) for key in (*STORY_FIELDS, *WORK_FIELD_ORDER)}
        for key in ("country", "original_language"):  # the services take ids
            values[key] = values[key].pk if values[key] is not None else None
        if change:
            changes = {key: values[key] for key in form.changed_data if key in values}
            saved = services.update_fiction(obj.pk, mode=mode, now=now, changes=changes)
            self.save_nsfw(request, obj, form)
        else:
            saved = services.create_fiction(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                format=values["format"],
                chapter_count=values["chapter_count"],
                progress=values["progress"] or "",
                nsfw=data.get("nsfw", False),
                work=vault.work_data(values),
            )
        obj.pk = saved.pk
        self.save_new_run(request, obj, form)
