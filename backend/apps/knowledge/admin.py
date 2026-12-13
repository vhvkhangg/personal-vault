"""The PRIVATE-mode note editor. Every edit goes through the entry services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.contrib.admin.views.main import ChangeList
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils import timezone

from apps.knowledge import selectors, services
from apps.knowledge.displays import excerpt
from apps.knowledge.models import Note
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import (
    SENSITIVITY_FIELDS,
    EntryAdminMixin,
    TagFilter,
    TitledEntryForm,
    entry_tag_choices,
)
from apps.vault.models import NameLanguage
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    AdminBase = admin.ModelAdmin[Note]
else:
    AdminBase = admin.ModelAdmin

FORM_FIELDS = ("name", "body", "tags", "favorite", *SENSITIVITY_FIELDS)
TAG_NAMES = "pv_tag_names"


class NoteForm(TitledEntryForm):
    mode = PrivacyMode.PUBLIC

    body = forms.CharField(
        label="Nội dung",
        required=False,
        widget=forms.Textarea(attrs={"rows": 20}),
        help_text=(
            "Viết bằng markdown, ví dụ: ## Tiêu đề nhỏ, - gạch đầu dòng, **chữ đậm**. "
            "Để trống được. Admin hiện nguyên văn; bản trình bày đẹp có ở giao diện sau."
        ),
    )
    tags = forms.MultipleChoiceField(
        label="Tag",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=(
            "Thêm tag mới ở Dữ liệu chung → Tag. Nhóm chỉ chọn một (như Kết thúc) nhận một tag."
        ),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if "name" in self.fields:
            self.fields[
                "name"
            ].help_text = "Ví dụ: Cách pha cà phê phin. Hai ghi chú trùng tiêu đề vẫn lưu được."

    def clean_body(self) -> str:
        try:
            return services.clean_body(self.cleaned_data["body"])
        except services.InvalidNoteBody as error:
            raise forms.ValidationError(error.public_message) from error

    def clean_tags(self) -> list[UUID]:
        tag_ids = [UUID(value) for value in self.cleaned_data["tags"]]
        try:
            vault.check_tag_choice(tag_ids, mode=self.mode)
        except (vault.OneTagPerGroup, vault_reads.TagNotFound) as error:
            raise forms.ValidationError(error.public_message) from error
        return tag_ids

    class Meta:
        model = Note
        fields = FORM_FIELDS


@admin.register(Note)
class NoteAdmin(EntryAdminMixin, AdminBase):
    form = NoteForm
    fields = FORM_FIELDS
    list_display = ("title", "snippet", "tag_names", "star", "updated")
    list_filter = (TagFilter, "favorite")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Note]:
        return selectors.list_notes(mode=request_mode(request))

    def get_form(
        self, request: HttpRequest, obj: Note | None = None, change: bool = False, **kwargs: Any
    ) -> type[NoteForm]:
        form = cast("type[NoteForm]", super().get_form(request, obj, change=change, **kwargs))
        form.mode = request_mode(request)
        field = form.base_fields.get("tags")
        if isinstance(field, forms.MultipleChoiceField):
            field.choices = entry_tag_choices(mode=form.mode)
            if obj is not None:
                field.initial = [
                    tag.pk for tag in vault_reads.list_entry_tags(obj.pk, mode=form.mode)
                ]
        return form

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        page = super().get_changelist_instance(request)
        notes: QuerySet[Note] = page.result_list
        tags = vault_reads.tags_by_entry(notes, mode=request_mode(request))
        for note in notes:
            setattr(note, TAG_NAMES, ", ".join(tags.get(note.pk, [])))
        return page

    @admin.display(description="Tiêu đề")
    def title(self, obj: Note) -> str:
        return self.primary_name(obj)

    @admin.display(description="Trích đoạn")
    def snippet(self, obj: Note) -> str:
        return excerpt(obj.body)

    @admin.display(description="Tag")
    def tag_names(self, obj: Note) -> str:
        names: str = getattr(obj, TAG_NAMES, "")
        return names

    @admin.display(description="★", empty_value="")
    def star(self, obj: Note) -> str:
        return "★" if obj.favorite else ""

    @admin.display(description="Cập nhật")
    def updated(self, obj: Note) -> str:
        return timezone.localtime(obj.updated_at).strftime("%d/%m/%Y %H:%M")

    def save_model(self, request: HttpRequest, obj: Note, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        if change:
            saved = services.update_note(obj.pk, mode=mode, now=now, changes={"body": data["body"]})
            self.save_entry_extras(request, saved, form)
            self.save_sensitivity(request, saved, form)
        else:
            saved = services.create_note(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                body=data["body"],
                nsfw=data["nsfw"],
                sensitivity_override=data["sensitivity_override"] or None,
            )
            self.save_entry_extras(request, saved, form)
        obj.pk = saved.pk
