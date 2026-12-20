"""The PRIVATE-mode note editor. Every edit goes through the entry services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils import timezone

from apps.knowledge import selectors, services
from apps.knowledge.displays import excerpt
from apps.knowledge.models import Note
from apps.vault import services as vault
from apps.vault.admin_kit import (
    SENSITIVITY_FIELDS,
    EntryAdminMixin,
    TagFilter,
    TaggedEntryForm,
)
from apps.vault.models import Entry, NameLanguage
from shared.clock import local_text
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    AdminBase = admin.ModelAdmin[Note]
else:
    AdminBase = admin.ModelAdmin

FORM_FIELDS = ("name", "body", "tags", "favorite", *SENSITIVITY_FIELDS)


class NoteForm(TaggedEntryForm):
    body = forms.CharField(
        label="Nội dung",
        required=False,
        widget=forms.Textarea(attrs={"rows": 20}),
        help_text=(
            "Viết bằng markdown, ví dụ: ## Tiêu đề nhỏ, - gạch đầu dòng, **chữ đậm**. "
            "Để trống được. Admin hiện nguyên văn; bản trình bày đẹp có ở giao diện sau."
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

    @admin.display(description="Tiêu đề")
    def title(self, obj: Note) -> str:
        return self.primary_name(obj)

    @admin.display(description="Trích đoạn")
    def snippet(self, obj: Note) -> str:
        return excerpt(obj.body)

    @admin.display(description="Cập nhật")
    def updated(self, obj: Note) -> str:
        return local_text(obj.updated_at, zone=timezone.get_current_timezone())

    def update_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Note:
        data = form.cleaned_data
        return services.update_note(
            obj.pk, mode=mode, now=vault.clock.now(), changes={"body": data["body"]}
        )

    def create_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Note:
        data = form.cleaned_data
        return services.create_note(
            mode=mode,
            now=vault.clock.now(),
            names=[vault.NewName(data["name"], NameLanguage.VI)],
            body=data["body"],
            nsfw=data["nsfw"],
            sensitivity_override=data["sensitivity_override"] or None,
        )
