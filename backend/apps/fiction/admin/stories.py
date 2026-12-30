"""Story admin. Every write goes through the services: fiction's own for the story's
fields, vault's for the NSFW mark and the trash (AGENTS.md hard rule 4)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from django import forms
from django.contrib import admin, messages
from django.db.models import QuerySet
from django.forms.utils import flatatt
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from apps.fiction import selectors, services
from apps.fiction.models import (
    CHAPTER_COUNT_HELP,
    CHAPTER_COUNT_MESSAGE,
    CHAPTERS_MAX,
    PROGRESS_MESSAGE,
    PROGRESS_SELECT_HELP,
    PROGRESS_TYPED_HELP,
    STATUS_LABELS,
    VOLUME_CHAPTERS_HELP,
    Chapter,
    Fiction,
)
from apps.people import selectors as selectors_people
from apps.vault import services as vault
from apps.vault.admin_arcs import ArcsAdminMixin
from apps.vault.admin_kit import (
    EntryAdminMixin,
    NamedEntryForm,
    WholeNumberField,
    number_formfield,
)
from apps.vault.admin_parts import marked_part_line
from apps.vault.models import WORK_FIELD_ORDER, WORK_YEAR_MESSAGE, NameLanguage
from shared.privacy import request_mode
from shared.work_place import Place, place_order, read_place, show_place

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    AdminBase = admin.ModelAdmin[Fiction]
else:
    AdminBase = admin.ModelAdmin

STORY_FIELDS = ("format", "chapter_count", "volume_chapters", "progress")
_AFTER_STATUS = WORK_FIELD_ORDER.index("status") + 1
# Keep "Tiến độ" right after "Trạng thái" (docs/modules/fiction.md → Models).
FORM_FIELDS = [
    "format",
    "chapter_count",
    "volume_chapters",
    *WORK_FIELD_ORDER[:_AFTER_STATUS],
    "progress",
    *WORK_FIELD_ORDER[_AFTER_STATUS:],
]
_AFTER_REVIEW = FORM_FIELDS.index("review") + 1
CREDITS_ATTR = "pv_credits"  # set by `get_object`, read by `credits`
MARKED_CHAPTERS_ATTR = "pv_marked_chapters"
CHAPTER_COUNTS_ATTR = "pv_chapter_counts"
_NO_AUTOFILL = {"autocomplete": "off"}


class _FastSelect(forms.Select):
    """Render up to 20,000 chapter choices directly instead of including a template per option."""

    def render(
        self,
        name: str,
        value: Any,
        attrs: dict[str, Any] | None = None,
        renderer: Any = None,
    ) -> SafeString:
        final = self.build_attrs(self.attrs, {"name": name, **(attrs or {})})
        selected = "" if value is None else str(value)
        options = format_html_join(
            "",
            '<option value="{}"{}>{}</option>',
            (
                (val, " selected" if str(val) == selected else "", label)
                for val, label in self.choices
            ),
        )
        return format_html("<select{}>{}</select>", flatatt(final), options)


class StatusFilter(admin.SimpleListFilter):
    """The status filter with this module's labels ("đọc")."""

    title = "trạng thái"
    parameter_name = "status"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return list(STATUS_LABELS.items())

    def queryset(self, request: HttpRequest, queryset: QuerySet[Fiction]) -> QuerySet[Fiction]:
        value = self.value()
        return queryset.filter(status=value) if value else queryset


class FictionForm(NamedEntryForm):
    status = forms.ChoiceField(
        choices=[("", "---------"), *STATUS_LABELS.items()], required=False, label="Trạng thái"
    )
    chapter_count = WholeNumberField(
        label="Số chương",
        required=False,
        help_text=CHAPTER_COUNT_HELP,
        error_messages={"invalid": CHAPTER_COUNT_MESSAGE},
    )
    volume_chapters = forms.CharField(
        label="Số chương từng quyển",
        required=False,
        help_text=VOLUME_CHAPTERS_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )
    progress = forms.CharField(
        label="Tiến độ",
        required=False,
        help_text=PROGRESS_TYPED_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )

    class Meta:
        model = Fiction
        fields = [f for f in FORM_FIELDS if f != "progress"]
        formfield_callback = number_formfield  # `year`
        error_messages: ClassVar[dict[str, Any]] = {
            "year": dict.fromkeys(("invalid", "min_value", "max_value"), WORK_YEAR_MESSAGE)
        }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Hành trình phương Bắc")
        current = None if self.instance._state.adding else self.instance.progress_place
        if not self.instance._state.adding and self.instance.chapter_count:
            choices = selectors.chapter_choices(self.instance.pk, mode=self.mode)
            if current is not None and current not in choices:
                choices = sorted([*choices, current], key=place_order)
            self.fields["progress"] = forms.ChoiceField(
                label="Tiến độ",
                required=False,
                help_text=PROGRESS_SELECT_HELP,
                choices=[("", "Chưa chọn"), *((show_place(p), show_place(p)) for p in choices)],
                widget=_FastSelect(attrs=_NO_AUTOFILL),
                error_messages={"invalid_choice": PROGRESS_MESSAGE},
            )
        self.initial["progress"] = "" if current is None else show_place(current)

    def clean_chapter_count(self) -> int | None:
        value: int | None = self.cleaned_data.get("chapter_count")
        if value is not None and not 0 <= value <= CHAPTERS_MAX:
            raise forms.ValidationError(CHAPTER_COUNT_MESSAGE)
        return value

    def clean_volume_chapters(self) -> str:
        raw: str = self.cleaned_data.get("volume_chapters") or ""
        try:
            parsed = services.parse_volume_chapters(raw)
        except services.InvalidVolumeChapters as error:
            raise forms.ValidationError(error.public_message) from None
        return services.format_volume_chapters(parsed)

    def clean_progress(self) -> Place | None:
        raw = (self.cleaned_data.get("progress") or "").strip()
        if not raw:
            return None
        try:
            return read_place(raw)
        except ValueError:
            raise forms.ValidationError(PROGRESS_MESSAGE) from None

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        if "volume_chapters" not in self.errors and "chapter_count" not in self.errors:
            adding = self.instance._state.adding
            if adding:
                to_check: dict[str, object] = {
                    "volume_chapters": data.get("volume_chapters", ""),
                    "chapter_count": data.get("chapter_count"),
                }
            else:
                to_check = {}
                if "volume_chapters" in self.changed_data:
                    to_check["volume_chapters"] = data.get("volume_chapters", "")
                if "chapter_count" in self.changed_data:
                    to_check["chapter_count"] = data.get("chapter_count")
            try:
                services.check_volumes_and_count(
                    to_check,
                    current_volumes="" if adding else self.instance.volume_chapters,
                    creating=adding,
                )
            except services.ChapterCountManagedByVolumes as error:
                self.add_error("chapter_count", error.public_message)
            except services.InvalidVolumeChapters as error:
                self.add_error("volume_chapters", error.public_message)
            except services.InvalidChapterCount as error:
                self.add_error("chapter_count", error.public_message)
        return data

    def _post_clean(self) -> None:
        if self.errors:
            return
        volumes_text = self.cleaned_data.get("volume_chapters") or ""
        if volumes_text:
            self.cleaned_data["chapter_count"] = sum(services.parse_volume_chapters(volumes_text))
        super()._post_clean()  # type: ignore[misc]  # django-stubs omits BaseModelForm._post_clean


def _chapters_summary(story: Fiction, row_count: int, noted_count: int) -> str:
    volumes = story.volume_list
    chapter_count = story.chapter_count or 0
    if not chapter_count and not row_count:
        return "Chưa có chương nào"
    parts: list[str] = []
    if volumes:
        parts.append(f"{len(volumes)} quyển")
    if chapter_count:
        parts.append(f"{chapter_count} chương")
    elif not noted_count:
        parts.append(f"{row_count} chương")
    if noted_count:
        parts.append(f"{noted_count} có ghi chép")
    return " · ".join(parts)


@admin.register(Fiction)
class FictionAdmin(ArcsAdminMixin, EntryAdminMixin, AdminBase):
    form = FictionForm
    change_form_template = "fiction/change_form.html"
    list_display = ["primary_name", "format", "status_label", "year"]
    list_filter = ["format", StatusFilter]
    readonly_fields = ["marked_chapters", "ai_summaries", "chapters", "credits", "adaptations"]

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
            mode = request_mode(request)
            setattr(story, CREDITS_ATTR, selectors_people.list_credits(story.pk, mode=mode))
            setattr(story, MARKED_CHAPTERS_ATTR, selectors.marked_chapters(story.pk, mode=mode))
            setattr(story, CHAPTER_COUNTS_ATTR, selectors.chapter_counts(story.pk, mode=mode))
        return story

    @admin.display(description="Chương hay")
    def marked_chapters(self, obj: Fiction) -> SafeString | str:
        items: list[Chapter] = getattr(obj, MARKED_CHAPTERS_ATTR, [])
        if not items:
            return "—"
        lines = (
            (
                reverse("admin:fiction_chapter_change", args=[chapter.pk]),
                marked_part_line(show_place(chapter.place), chapter),
            )
            for chapter in items
        )
        return format_html_join("", '<p><a href="{}">{}</a></p>', lines)

    @admin.display(description="Tóm tắt bằng AI")
    def ai_summaries(self, obj: Fiction) -> SafeString:
        return format_html(
            '<a href="{}">Tóm tắt bằng AI</a>', reverse("summaries:page", args=[obj.pk])
        )

    @admin.display(description="Các chương")
    def chapters(self, obj: Fiction) -> SafeString:
        row_count, noted_count = getattr(obj, CHAPTER_COUNTS_ATTR, (0, 0))
        summary = _chapters_summary(obj, row_count, noted_count)
        view_url = reverse("admin:fiction_chapter_changelist") + f"?story={obj.pk}"
        add_url = reverse("admin:fiction_chapter_add") + f"?story={obj.pk}"
        return format_html(
            '<p>{}</p><p><a href="{}">Xem</a> · <a href="{}">Thêm chương</a></p>',
            summary,
            view_url,
            add_url,
        )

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
        return (
            *FORM_FIELDS[:_AFTER_REVIEW],
            "marked_chapters",
            *FORM_FIELDS[_AFTER_REVIEW:],
            "arcs",
            "ai_summaries",
            "chapters",
            "credits",
            "adaptations",
        )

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
                volume_chapters=values["volume_chapters"] or "",
                progress=values["progress"],
                nsfw=data.get("nsfw", False),
                work=vault.work_data(values),
            )
        obj.pk = saved.pk

    def response_change(self, request: HttpRequest, obj: Fiction) -> HttpResponse:
        if "_next_chapter" in request.POST:
            try:
                moved = services.next_chapter(
                    obj.pk, mode=request_mode(request), now=vault.clock.now()
                )
            except services.AtLastChapter as error:
                messages.warning(request, error.public_message)
            else:
                place = moved.progress_place
                assert place is not None  # noqa: S101 - next_chapter always sets a place
                messages.success(request, f"Tiến độ: {show_place(place)}.")
            return HttpResponseRedirect(reverse("admin:fiction_fiction_change", args=[obj.pk]))
        return super().response_change(request, obj)
