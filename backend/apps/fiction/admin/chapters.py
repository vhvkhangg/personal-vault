"""Chapter admin. Every write goes through `fiction.services` (AGENTS.md hard rule 4),
with stale-form and stale-delete protection, returning to the owning story on save/delete."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.html import format_html

from apps.fiction import selectors, services
from apps.fiction.models import (
    CHAPTER_NUMBER_HELP,
    CHAPTER_NUMBER_MESSAGE,
    VOLUME_HELP,
    VOLUME_MESSAGE,
    Chapter,
)
from apps.vault import services as vault
from apps.vault.admin_kit import EntryChoiceField, FormModeMixin, StaleDeleteMixin, StaleFormMixin
from shared.privacy import PrivacyMode, request_mode
from shared.work_place import (
    VOLUME_MAX,
    clean_place_number_text,
    format_decimal,
    show_place,
)

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    ChapterAdminBase = admin.ModelAdmin[Chapter]
    ChapterFormBase = forms.ModelForm[Chapter]
else:
    ChapterAdminBase = admin.ModelAdmin
    ChapterFormBase = forms.ModelForm

_DELETE_BACK_ATTR = "_pv_story_change_url"
_NO_AUTOFILL = {"autocomplete": "off"}


class StoryFilter(admin.SimpleListFilter):
    """Chapters of one story (the story page links here with `?story=<id>`)."""

    title = "truyện"
    parameter_name = "story"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        chosen = request.GET.get(self.parameter_name) or ""
        try:
            UUID(chosen)
        except ValueError:
            return []
        return [(chosen, "Truyện đang chọn")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Chapter]) -> QuerySet[Chapter]:
        try:
            story_id = UUID(self.value() or "")
        except ValueError:
            return queryset
        return queryset.filter(story_id=story_id)


class ChapterForm(ChapterFormBase):
    mode = PrivacyMode.PUBLIC  # set per request by `FormModeMixin.get_form` (fail-closed)

    volume = forms.IntegerField(
        label="quyển",
        required=False,
        help_text=VOLUME_HELP,
        widget=forms.NumberInput(attrs=_NO_AUTOFILL),
        error_messages={"invalid": VOLUME_MESSAGE},
    )
    number = forms.CharField(
        label="số",
        help_text=CHAPTER_NUMBER_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
        error_messages={"required": CHAPTER_NUMBER_MESSAGE},
    )
    title = forms.CharField(
        label="tên chương",
        required=False,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )

    class Meta:
        model = Chapter
        fields = ("story", "volume", "kind", "number", "title", "marked", "note", "summary")
        widgets: ClassVar[dict[str, Any]] = {
            "kind": forms.Select(attrs=_NO_AUTOFILL),
            "note": forms.Textarea(attrs={"rows": 3, **_NO_AUTOFILL}),
            "summary": forms.Textarea(attrs={"rows": 5, **_NO_AUTOFILL}),
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self.instance._state.adding:
            self.initial["volume"] = None if self.instance.volume == 0 else self.instance.volume
            self.initial["number"] = format_decimal(self.instance.number)

    def clean_volume(self) -> int:
        value: int | None = self.cleaned_data.get("volume")
        if value is None:
            return 0
        if not 1 <= value <= VOLUME_MAX:
            raise forms.ValidationError(VOLUME_MESSAGE)
        return value

    def clean_number(self) -> Any:
        raw: str = self.cleaned_data.get("number") or ""
        try:
            return clean_place_number_text(raw)
        except ValueError:
            raise forms.ValidationError(CHAPTER_NUMBER_MESSAGE) from None

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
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
            cleaned_part = vault.clean_part(
                part_changes,
                current=None if adding else self.instance,
                mark_off_error=services.ChapterNoteNeedsMark,
            )
        except vault.PartTitleTooLong as error:
            self.add_error("title", error.public_message)
        except services.ChapterNoteNeedsMark as error:
            self.add_error("marked", error.public_message)
        except vault.InvalidPartValue as error:
            raise forms.ValidationError(error.public_message) from None
        else:
            for key, value in cleaned_part.items():
                data[key] = value

        locator_fields = (
            ("story", "volume", "kind", "number") if adding else ("volume", "kind", "number")
        )
        if all(field not in self.errors and field in data for field in locator_fields):
            story_id = data["story"].pk if adding else self.instance.story_id
            try:
                services.check_chapter_unique(
                    story_id,
                    mode=self.mode,
                    volume=data["volume"],
                    kind=data["kind"],
                    number=data["number"],
                    exclude=None if adding else self.instance.pk,
                )
            except services.DuplicateChapter as error:
                raise forms.ValidationError(error.public_message) from None
        return data

    def _post_clean(self) -> None:
        if self.errors:
            return
        super()._post_clean()  # type: ignore[misc]  # django-stubs omits BaseModelForm._post_clean


@admin.register(Chapter)
class ChapterAdmin(StaleDeleteMixin, StaleFormMixin, FormModeMixin, ChapterAdminBase):
    form = ChapterForm
    list_display = ("story_name", "place_display", "title", "marked")
    list_filter = ("marked", StoryFilter)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Chapter]:
        return selectors.list_chapter_rows(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Chapter | None = None) -> tuple[str, ...]:
        common = ("volume", "kind", "number", "title", "marked", "note", "summary")
        return ("story", *common) if obj is None else ("story_link", *common)

    def get_readonly_fields(
        self, request: HttpRequest, obj: Chapter | None = None
    ) -> tuple[str, ...]:
        return () if obj is None else ("story_link",)

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        if db_field.name == "story":
            stories = selectors.list_fiction(mode=request_mode(request))
            return cast(
                EntryChoiceField,
                db_field.formfield(form_class=EntryChoiceField, queryset=stories, **kwargs),
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)  # type: ignore[return-value]  # django-stubs returns Optional

    @admin.display(description="truyện")
    def story_name(self, obj: Chapter) -> str:
        return getattr(obj, selectors.CHAPTER_STORY_NAME, None) or "—"

    @admin.display(description="chương")
    def place_display(self, obj: Chapter) -> str:
        return show_place(obj.place)

    @admin.display(description="truyện")
    def story_link(self, obj: Chapter) -> SafeString:
        return format_html(
            '<a href="{}">{}</a>', self._story_change_url(obj.story_id), self.story_name(obj)
        )

    @staticmethod
    def _story_change_url(story_id: UUID) -> str:
        return reverse("admin:fiction_fiction_change", args=[story_id])

    def save_model(self, request: HttpRequest, obj: Chapter, form: Any, change: bool) -> None:
        data, mode = form.cleaned_data, request_mode(request)
        volume = None if data["volume"] == 0 else data["volume"]
        if change:
            changes: dict[str, object] = {}
            for key in ("kind", "number", "title", "note", "summary"):
                if key in form.changed_data:
                    changes[key] = data[key]
            if "volume" in form.changed_data:
                changes["volume"] = volume
            if "marked" in form.changed_data or data.get("marked") != obj.marked:
                changes["marked"] = bool(data.get("marked"))
            saved = services.update_chapter(obj.pk, mode=mode, changes=changes)
        else:
            saved = services.add_chapter(
                data["story"].pk,
                mode=mode,
                volume=volume,
                kind=data["kind"],
                number=data["number"],
                title=data.get("title", ""),
                marked=True if data.get("marked") else None,
                note=data.get("note", ""),
                summary=data.get("summary", ""),
            )
        obj.pk = saved.pk
        obj.story_id = saved.story_id

    def _after_save(
        self, request: HttpRequest, obj: Chapter, response: HttpResponse
    ) -> HttpResponse:
        if "_addanother" in request.POST:
            return HttpResponseRedirect(
                reverse("admin:fiction_chapter_add") + f"?story={obj.story_id}"
            )
        if "_continue" in request.POST or "_popup" in request.POST:
            return response
        return HttpResponseRedirect(self._story_change_url(obj.story_id))

    def response_add(
        self, request: HttpRequest, obj: Chapter, post_url_continue: str | None = None
    ) -> HttpResponse:
        return self._after_save(request, obj, super().response_add(request, obj, post_url_continue))

    def response_change(self, request: HttpRequest, obj: Chapter) -> HttpResponse:
        return self._after_save(request, obj, super().response_change(request, obj))

    def _describe(self, chapter: Chapter) -> str:
        parts = (self.story_name(chapter), show_place(chapter.place), chapter.title)
        return " · ".join(part for part in parts if part)

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [self._describe(chapter) for chapter in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: Chapter) -> None:
        setattr(request, _DELETE_BACK_ATTR, self._story_change_url(obj.story_id))
        services.remove_chapter(obj.pk, mode=request_mode(request))

    def response_delete(self, request: HttpRequest, obj_display: str, obj_id: Any) -> HttpResponse:
        response = super().response_delete(request, obj_display, obj_id)
        if "_popup" in request.POST:
            return response
        target: str = getattr(request, _DELETE_BACK_ATTR)
        return HttpResponseRedirect(target)

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Chapter]) -> None:
        mode = request_mode(request)
        for chapter in queryset:
            services.remove_chapter(chapter.pk, mode=mode)
