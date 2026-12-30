from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django import forms
from django.apps import apps as django_apps
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import QuerySet, Value
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST, require_safe

from apps.media import errors, selectors, services
from apps.media.admin_check import page_context
from apps.media.admin_trash import entry_label, picture_label
from apps.media.models import CAPTION_HELP, Media
from apps.sync.services import SyncError
from apps.vault import selectors as vault
from apps.vault.admin_kit import (
    EntryKindChoiceField,
    StaleFormMixin,
    TrashDeleteMixin,
    api_address,
    check_page_mode,
)
from apps.vault.models import Entry
from shared.clock import local_text
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    AdminBase = admin.ModelAdmin[Media]
    EditFormBase = forms.ModelForm[Media]
else:
    AdminBase = admin.ModelAdmin
    EditFormBase = forms.ModelForm

PAGE_MODE_ATTR = "pv_page_mode"
ADD_CAPTION_HELP = "Dùng cho mọi ảnh lần này; sửa từng ảnh sau."
TRASH_ONE_QUESTION = "Bỏ ảnh này vào Thùng rác?"
TRASH_MANY_QUESTION = "Bỏ những ảnh này vào Thùng rác?"
IN_TEXT_MESSAGE = "Ảnh này đang nằm trong nội dung ghi chú."
TRASHED_MESSAGE = "Đã bỏ ảnh vào Thùng rác."


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    widget = MultipleFileInput

    def clean(self, data: Any, initial: Any = None) -> list[UploadedFile[bytes]]:
        if not data:
            raise forms.ValidationError(errors.NoPicture.public_message)
        clean_one = super().clean
        return [clean_one(file, initial) for file in data]


class AddMediaForm(forms.Form):
    entry = EntryKindChoiceField(
        queryset=None,
        label="Mục",
        help_text="Ảnh thuộc về mục này và ẩn theo mục. Ví dụ: Truyện A (Truyện).",
    )
    pictures = MultipleFileField(
        label="Tệp ảnh",
        help_text=(
            "JPG, PNG, WebP hoặc GIF, tối đa 30 MB mỗi ảnh, 10 ảnh mỗi lần. "
            "Ảnh đầu tiên của một mục thành ảnh chính."
        ),
        allow_empty_file=True,
    )
    caption = forms.CharField(
        label="Chú thích",
        required=False,
        help_text=ADD_CAPTION_HELP,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )

    def __init__(self, *args: Any, mode: PrivacyMode, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        field = cast("EntryKindChoiceField", self.fields["entry"])
        field.queryset = vault.entry_rows(Entry.objects.all(), mode=mode)
        field.choices = [
            ("", "---------"),
            *((row.pk, field.label_from_instance(row)) for row in vault.picker_entries(mode=mode)),
        ]

    def clean_caption(self) -> str:
        try:
            return services.clean_caption(self.cleaned_data["caption"])
        except errors.InvalidMediaValue as error:
            raise forms.ValidationError(error.public_message) from error


class EditMediaForm(EditFormBase):
    caption = forms.CharField(
        label="Chú thích",
        required=False,
        help_text=CAPTION_HELP,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )

    class Meta:
        model = Media
        fields = ("is_primary", "caption")

    def clean_caption(self) -> str:
        try:
            return services.clean_caption(self.cleaned_data["caption"])
        except errors.InvalidMediaValue as error:
            raise forms.ValidationError(error.public_message) from error


class EntryKindFilter(admin.SimpleListFilter):
    title = "loại mục"
    parameter_name = "kind"

    def lookups(self, request: HttpRequest, model_admin: AdminBase) -> list[tuple[str, str]]:
        kinds = (
            model_admin.get_queryset(request)
            .order_by()
            .values_list("entry__kind", flat=True)
            .distinct()
        )
        return [(kind, vault.kind_label(kind)) for kind in kinds]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Media]) -> QuerySet[Media]:
        selected = self.value()
        return queryset if selected is None else queryset.filter(entry__kind=selected)


@admin.register(Media)
class MediaAdmin(TrashDeleteMixin, StaleFormMixin, AdminBase):
    form = EditMediaForm
    list_display = (
        "thumbnail",
        "entry_display",
        "caption_display",
        "is_primary",
        "dimensions",
        "added",
    )
    list_display_links = ("entry_display",)
    list_filter = (EntryKindFilter, "is_primary")
    readonly_fields = ("thumbnail", "entry_display", "dimensions", "added")
    fields = (*readonly_fields, "is_primary", "caption")
    ordering = ("-created_at", "-id")
    change_list_template = "media/change_list.html"  # the button "Kiểm tra ảnh"

    def get_urls(self) -> list[URLPattern]:
        check = self.admin_site.admin_view(require_safe(self.check_view))
        start = self.admin_site.admin_view(require_POST(self.check_start_view))
        repair = self.admin_site.admin_view(require_POST(self.repair_view))
        return [
            path("check/", check, name="media_media_check"),
            path("check/start/", start, name="media_media_check_start"),
            path("check/repair/", repair, name="media_media_repair"),
            *super().get_urls(),
        ]

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        can_check = self.has_change_permission(request)
        return super().changelist_view(request, {"can_check": can_check, **(extra_context or {})})

    def check_view(self, request: HttpRequest) -> HttpResponse:
        """ "Kiểm tra ảnh": what a look at names and sizes finds. It starts nothing."""
        if not self.has_change_permission(request):
            raise PermissionDenied
        context = {
            **self.admin_site.each_context(request),
            "title": "Kiểm tra ảnh",
            "opts": self.opts,
            **page_context(mode=request_mode(request)),
        }
        request.current_app = self.admin_site.name
        return TemplateResponse(request, "media/check.html", context)

    def check_start_view(self, request: HttpRequest) -> HttpResponse:
        return self._start_work(request, lambda mode: services.start_check())

    def repair_view(self, request: HttpRequest) -> HttpResponse:
        return self._start_work(request, lambda mode: services.start_repair(mode=mode))

    def _start_work(
        self, request: HttpRequest, start: Callable[[PrivacyMode], None]
    ) -> HttpResponse:
        if not self.has_change_permission(request):
            raise PermissionDenied
        page = reverse("admin:media_media_check")
        refused = check_page_mode(request, back_to=page)
        if refused is not None:
            return refused
        try:
            start(request_mode(request))
        except (vault.VaultError, SyncError) as error:
            messages.error(request, error.public_message)
        return HttpResponseRedirect(page)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Media]:
        mode = request_mode(request)
        # A column gets the row and not the request, so each row carries the page's mode.
        return selectors.admin_rows(mode=mode).annotate(**{PAGE_MODE_ATTR: Value(mode.value)})

    @admin.display(description="Ảnh")
    def thumbnail(self, obj: Media) -> str:
        problem = services.picture_problem(obj)
        if problem is not None:
            return problem
        mode = PrivacyMode(getattr(obj, PAGE_MODE_ATTR, PrivacyMode.PUBLIC))
        return format_html(
            '<img src="{}" width="80" alt="{}">',
            api_address("media_small", obj.pk, mode=mode),
            obj.caption,
        )

    @admin.display(description="Mục")
    def entry_display(self, obj: Media) -> str:
        return entry_label(obj)

    @admin.display(description="Chú thích", empty_value="—")
    def caption_display(self, obj: Media) -> str | None:
        return f"{obj.caption[:60]}…" if len(obj.caption) > 60 else obj.caption or None

    @admin.display(description="Kích thước")
    def dimensions(self, obj: Media) -> str:
        return f"{obj.width} \N{MULTIPLICATION SIGN} {obj.height}"

    @admin.display(description="Ngày thêm", ordering="created_at")
    def added(self, obj: Media) -> str:
        return local_text(obj.created_at, zone=timezone.get_current_timezone())

    def add_view(
        self, request: HttpRequest, form_url: str = "", extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:  # fmt: skip
        if not self.has_add_permission(request):
            raise PermissionDenied
        refused = self.keep_page_mode(request)  # as on the other add pages
        if refused is not None:
            return refused
        mode = request_mode(request)
        form = (
            AddMediaForm(request.POST, request.FILES, mode=mode)
            if request.method == "POST"
            else AddMediaForm(initial={"entry": _preset_entry(request)}, mode=mode)
        )
        if form.is_valid():
            data = form.cleaned_data
            try:
                rows = services.add_media(
                    data["entry"].pk, mode=mode, files=data["pictures"], caption=data["caption"]
                )
            except errors.FileError as error:
                form.add_error("pictures", f"{error.file_name}: {error.public_message}")
            except errors.InvalidMediaValue as error:
                form.add_error("caption", error.public_message)
            except (vault.VaultError, SyncError) as error:
                form.add_error(None, error.public_message)
            else:
                for row in rows:
                    self.log_addition(request, row, "")
                self.message_user(request, f"Đã thêm {len(rows)} ảnh.", messages.SUCCESS)
                target = _entry_change_url(
                    self.admin_site, request, _preset_entry(request), mode=mode
                ) or reverse("admin:media_media_changelist")
                return HttpResponseRedirect(target)
        context = {
            **self.admin_site.each_context(request),
            "title": "Thêm ảnh",
            "opts": self.opts,
            "form": form,
            "max_upload_files": services.MAX_UPLOAD_FILES,
            "max_upload_size": services.MAX_UPLOAD_SIZE,
            "upload_limit_message": errors.TooManyFiles.public_message,
            **(extra_context or {}),
        }
        request.current_app = self.admin_site.name
        return TemplateResponse(request, "media/add.html", context)

    def save_model(
        self, request: HttpRequest, obj: Media, form: forms.ModelForm[Media], change: bool
    ) -> None:
        changes: dict[str, object] = {
            field: form.cleaned_data[field]
            for field in ("is_primary", "caption")
            if field in form.changed_data
        }
        if changes:
            services.update_media(obj.pk, mode=request_mode(request), changes=changes)

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        in_text = services.pictures_in_text(objs)
        return [_delete_line(obj, in_text=in_text) for obj in objs], {}, set(), []

    def record_name(self, obj: Media) -> str:
        return picture_label(obj)

    def trash_question(self, rows: Sequence[Media]) -> str:
        return TRASH_ONE_QUESTION if len(rows) == 1 else TRASH_MANY_QUESTION

    def trashed_message(self, count: int) -> str:
        return TRASHED_MESSAGE

    def delete_model(self, request: HttpRequest, obj: Media) -> None:
        services.trash_media(obj.pk, mode=request_mode(request))

    @transaction.atomic
    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Media]) -> None:
        mode = request_mode(request)
        for row in queryset:
            services.trash_media(row.pk, mode=mode)


def _delete_line(picture: Media, *, in_text: set[UUID]) -> str:
    label = picture_label(picture)
    if picture.pk not in in_text:
        return label
    return format_html("{}<br>{}", label, IN_TEXT_MESSAGE)


def _preset_entry(request: HttpRequest) -> UUID | None:
    value = request.GET.get("entry")
    if value is None:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _entry_change_url(
    admin_site: admin.AdminSite,
    request: HttpRequest,
    entry_id: UUID | None,
    *,
    mode: PrivacyMode,
) -> str | None:
    """The admin edit URL of `?entry=<id>` when live, visible in `mode`, and registered."""
    if entry_id is None:
        return None
    try:
        entry = vault.get_entry(entry_id, mode=mode)
        model = django_apps.get_model(entry.kind)
    except vault.EntryNotFound, LookupError, ValueError:
        return None
    if not admin_site.is_registered(model):
        return None
    if not admin_site.get_model_admin(model).has_change_permission(request):
        return None
    return reverse(
        f"admin:{model._meta.app_label}_{model._meta.model_name}_change",
        args=[entry.pk],
        current_app=admin_site.name,
    )
