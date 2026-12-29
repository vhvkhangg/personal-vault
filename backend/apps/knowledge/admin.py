"""The note editor. Every edit goes through the entry services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.urls import URLPattern, path
from django.utils import timezone
from django.views.decorators.http import require_safe

from apps.knowledge import selectors, services
from apps.knowledge.displays import excerpt
from apps.knowledge.models import Note
from apps.knowledge.page import note_page
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import EntryAdminMixin, TagFilter, TaggedEntryForm
from apps.vault.models import Entry, NameLanguage
from shared.clock import local_text
from shared.privacy import PrivacyMode, request_mode
from shared.text import normalize_name

if TYPE_CHECKING:
    AdminBase = admin.ModelAdmin[Note]
else:
    AdminBase = admin.ModelAdmin

FORM_FIELDS = ("name", "body", "tags", "favorite")
KEPT_TITLE_MESSAGE = "Giữ tên cũ làm tên khác vì có {n} ghi chú đang liên kết tới."


class NoteForm(TaggedEntryForm):
    body = forms.CharField(
        label="Nội dung",
        required=False,
        widget=forms.Textarea(attrs={"rows": 20}),
        help_text=(
            "Viết bằng markdown, ví dụ: ## Tiêu đề nhỏ, - gạch đầu dòng, **chữ đậm**. "
            "Để trống được. Lưu xong, bấm “Xem trình bày” để xem bản đã trình bày. "
            "Dùng được cú pháp Obsidian: [[Tiêu đề]] để liên kết sang ghi chú khác, "
            "==tô sáng==, - [ ] việc cần làm, > [!note] khung ghi chú."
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
    change_form_template = "knowledge/note_change_form.html"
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

    def get_urls(self) -> list[URLPattern]:
        read = self.admin_site.admin_view(require_safe(self.read_view))
        # The id stands last, so the renderer's links (a bare id) open the note beside this one.
        return [
            path("read/<uuid:note_id>", read, name="knowledge_note_read"),
            *super().get_urls(),
        ]

    def read_view(self, request: HttpRequest, note_id: UUID) -> HttpResponse:
        """ "Xem trình bày"."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        try:
            page = note_page(note_id, mode=request_mode(request))
        except vault_reads.EntryNotFound:
            raise Http404 from None
        context = {
            **self.admin_site.each_context(request),
            "note_id": note_id,
            "note_title": page.title or "—",
            "html": page.html,
            "links": page.links,
            "backlinks": page.backlinks,
            "shared_titles": page.shared_titles,
        }
        return TemplateResponse(request, "knowledge/read.html", context)

    def render_change_form(
        self, request: HttpRequest, context: dict[str, Any], add: bool = False,
        change: bool = False, form_url: str = "", obj: Note | None = None,
    ) -> Any:  # fmt: skip
        if obj is not None:
            mode = request_mode(request)
            context.update(
                links=selectors.outgoing(obj, mode=mode),
                backlinks=selectors.backlinks(obj, mode=mode),
                shared_titles=selectors.shared_titles(obj, mode=mode),
            )
        return super().render_change_form(request, context, add, change, form_url, obj)

    def save_entry_extras(self, request: HttpRequest, obj: Entry, form: Any) -> None:
        old_title = normalize_name(self.primary_name(obj))
        super().save_entry_extras(request, obj, form)
        mode = request_mode(request)
        others = vault_reads.list_names(obj.pk, mode=mode).filter(is_primary=False)
        # It was the title, so it is another name now only when the rename kept it.
        if others.filter(normalized=old_title).exists():
            count = selectors.linking_count(old_title, mode=mode)
            messages.info(request, KEPT_TITLE_MESSAGE.format(n=count))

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
        )
