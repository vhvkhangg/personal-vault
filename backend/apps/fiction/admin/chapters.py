"""Chapter admin. Every write goes through `fiction.services` (AGENTS.md hard rule 4),
with stale-form and stale-delete protection, returning to the owning story on save/delete."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest

from apps.fiction import selectors, services
from apps.fiction.models import (
    CHAPTER_NUMBER_HELP,
    CHAPTER_NUMBER_MESSAGE,
    VOLUME_HELP,
    VOLUME_MESSAGE,
    Chapter,
)
from apps.vault.admin_kit import EntryChoiceField, NumberBox, WholeNumberField
from apps.vault.admin_parts import (
    WorkFilter,
    WorkPartAdminMixin,
    WorkPartFormMixin,
    part_changes_from_form,
)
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

_NO_AUTOFILL = {"autocomplete": "off"}


class StoryFilter(WorkFilter):
    """Chapters of one story (the story page links here with `?story=<id>`)."""

    title = "truyện"
    parameter_name = "story"
    selected_label = "Truyện đang chọn"
    field_id = "story_id"


class ChapterForm(WorkPartFormMixin, ChapterFormBase):
    mark_off_error = services.ChapterNoteNeedsMark

    volume = WholeNumberField(
        label="Quyển",
        required=False,
        help_text=VOLUME_HELP,
        error_messages={"invalid": VOLUME_MESSAGE},
    )
    number = forms.CharField(
        label="Số",
        help_text=CHAPTER_NUMBER_HELP,
        widget=NumberBox(inputmode="decimal"),
        error_messages={"required": CHAPTER_NUMBER_MESSAGE},
    )
    title = forms.CharField(
        label="Tên chương",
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
        self.clean_part_fields(data)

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


@admin.register(Chapter)
class ChapterAdmin(WorkPartAdminMixin, ChapterAdminBase):
    form = ChapterForm
    work_field = "story"
    work_change_url_name = "admin:fiction_fiction_change"
    part_add_url_name = "admin:fiction_chapter_add"
    work_name_attr = selectors.CHAPTER_STORY_NAME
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
        return self.work_name(obj)

    @admin.display(description="chương")
    def place_display(self, obj: Chapter) -> str:
        return show_place(obj.place)

    def record_name(self, obj: Chapter) -> str:
        return self.place_display(obj)

    @admin.display(description="truyện")
    def story_link(self, obj: Chapter) -> SafeString:
        return self.work_link_html(obj)

    def save_model(self, request: HttpRequest, obj: Chapter, form: Any, change: bool) -> None:
        data, mode = form.cleaned_data, request_mode(request)
        volume = None if data["volume"] == 0 else data["volume"]
        if change:
            changes = part_changes_from_form(form, obj)
            for key in ("kind", "number"):
                if key in form.changed_data:
                    changes[key] = data[key]
            if "volume" in form.changed_data:
                changes["volume"] = volume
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

    def describe_part(self, chapter: Chapter) -> str:
        parts = (self.story_name(chapter), show_place(chapter.place), chapter.title)
        return " · ".join(part for part in parts if part)

    def remove_part(self, part_id: UUID, *, mode: PrivacyMode) -> None:
        services.remove_chapter(part_id, mode=mode)
