from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from apps.media import errors, selectors, services
from apps.media.models import PRIVATE_HELP, Media
from apps.sync.services import SyncError
from apps.vault import selectors as vault
from apps.vault.admin_kit import EntryKindChoiceField
from apps.vault.models import Entry
from shared.privacy import PrivacyMode

if TYPE_CHECKING:
    AdminBase = admin.ModelAdmin[Media]
    EditFormBase = forms.ModelForm[Media]
else:
    AdminBase = admin.ModelAdmin
    EditFormBase = forms.ModelForm

PRIVATE = PrivacyMode.PRIVATE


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
        help_text="Ảnh thuộc về mục này và theo mức riêng tư của nó. Ví dụ: Truyện A (Truyện).",
    )
    pictures = MultipleFileField(
        label="Tệp ảnh",
        help_text=(
            "JPG, PNG, WebP hoặc GIF, tối đa 30 MB mỗi ảnh, 10 ảnh mỗi lần. "
            "Ảnh đầu tiên của một mục thành ảnh chính."
        ),
        allow_empty_file=True,
    )
    private = forms.BooleanField(label="Riêng tư", required=False, help_text=PRIVATE_HELP)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        field = cast("EntryKindChoiceField", self.fields["entry"])
        field.queryset = vault.entry_rows(Entry.objects.all(), mode=PRIVATE)
        field.choices = [
            ("", "---------"),
            *(
                (row.pk, field.label_from_instance(row))
                for row in vault.picker_entries(mode=PRIVATE)
            ),
        ]


class EditMediaForm(EditFormBase):
    class Meta:
        model = Media
        fields = ("is_primary", "is_private")

    def clean(self) -> dict[str, Any]:
        data = super().clean() or self.cleaned_data
        try:
            services.check_primary_and_private(
                primary=data.get("is_primary", False), private=data.get("is_private", False)
            )
        except errors.PrivateNotPrimary as error:
            raise forms.ValidationError(error.public_message) from None
        return data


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
class MediaAdmin(AdminBase):
    form = EditMediaForm
    list_display = ("thumbnail", "entry_display", "is_primary", "is_private", "dimensions", "added")
    list_display_links = ("entry_display",)
    list_filter = (EntryKindFilter, "is_primary", "is_private")
    readonly_fields = ("thumbnail", "entry_display", "dimensions", "added")
    fields = (*readonly_fields, "is_primary", "is_private")
    ordering = ("-created_at", "-id")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Media]:
        return selectors.admin_rows(mode=PRIVATE)

    @admin.display(description="Ảnh")
    def thumbnail(self, obj: Media) -> str:
        problem = services.picture_problem(obj)
        if problem is not None:
            return problem
        return format_html(
            '<img src="{}" width="80" alt="">', reverse("api:media_small", args=[obj.pk])
        )

    @admin.display(description="Mục")
    def entry_display(self, obj: Media) -> str:
        name = getattr(obj, vault.PRIMARY_NAME, None) or "—"
        return f"{name} ({vault.kind_label(obj.entry.kind)})"

    @admin.display(description="Kích thước")
    def dimensions(self, obj: Media) -> str:
        return f"{obj.width} \N{MULTIPLICATION SIGN} {obj.height}"

    @admin.display(description="Ngày thêm", ordering="created_at")
    def added(self, obj: Media) -> str:
        return timezone.localtime(obj.created_at).strftime("%d/%m/%Y %H:%M")

    def add_view(
        self, request: HttpRequest, form_url: str = "", extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:  # fmt: skip
        if not self.has_add_permission(request):
            raise PermissionDenied
        form = (
            AddMediaForm(request.POST, request.FILES)
            if request.method == "POST"
            else AddMediaForm()
        )
        if form.is_valid():
            data = form.cleaned_data
            try:
                rows = services.add_media(
                    data["entry"].pk, mode=PRIVATE, files=data["pictures"], private=data["private"]
                )
            except errors.FileError as error:
                form.add_error("pictures", f"{error.file_name}: {error.public_message}")
            except (vault.VaultError, SyncError) as error:
                form.add_error(None, error.public_message)
            else:
                for row in rows:
                    self.log_addition(request, row, "")
                self.message_user(request, f"Đã thêm {len(rows)} ảnh.", messages.SUCCESS)
                return HttpResponseRedirect(reverse("admin:media_media_changelist"))
        context = {
            **self.admin_site.each_context(request),
            "title": "Thêm ảnh",
            "opts": self.opts,
            "form": form,
            **(extra_context or {}),
        }
        request.current_app = self.admin_site.name
        return TemplateResponse(request, "media/add.html", context)

    def save_model(
        self, request: HttpRequest, obj: Media, form: forms.ModelForm[Media], change: bool
    ) -> None:
        services.change_media(obj.pk, mode=PRIVATE, primary=obj.is_primary, private=obj.is_private)

    def delete_model(self, request: HttpRequest, obj: Media) -> None:
        services.delete_media(obj.pk, mode=PRIVATE)

    @transaction.atomic
    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Media]) -> None:
        for row in queryset:
            services.delete_media(row.pk, mode=PRIVATE)
