"""Edit entry fields and all items in a single PRIVATE admin transaction."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from hashlib import sha256
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.views.main import ChangeList
from django.db.models import QuerySet
from django.forms.formsets import ManagementForm
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.utils import timezone
from django.utils.functional import cached_property

from apps.collection import selectors, services
from apps.collection.models import Collection, CollectionItem
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import (
    SENSITIVITY_FIELDS,
    EntryAdminMixin,
    EntryChoiceField,
    TagFilter,
    TaggedEntryForm,
)
from apps.vault.models import NAME_MAX_LENGTH, Entry, NameLanguage
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    AdminBase = admin.ModelAdmin[Collection]
    InlineBase = admin.TabularInline[CollectionItem, Collection]
    ItemFormBase = forms.ModelForm[CollectionItem]
    ItemFormSetBase = forms.BaseInlineFormSet[
        CollectionItem, Collection, forms.ModelForm[CollectionItem]
    ]
else:
    AdminBase = admin.ModelAdmin
    InlineBase = admin.TabularInline
    ItemFormBase = forms.ModelForm
    ItemFormSetBase = forms.BaseInlineFormSet

FORM_FIELDS = ("name", "description", "tags", "favorite", *SENSITIVITY_FIELDS)
TAG_NAMES = "pv_tag_names"
ITEM_SNAPSHOT = "ITEM_SNAPSHOT"


class CollectionForm(TaggedEntryForm):
    name = forms.CharField(
        label="Tên",
        widget=forms.TextInput(attrs={"autocomplete": "off", "maxlength": NAME_MAX_LENGTH}),
        help_text="Ví dụ: Top truyện cổ trang. Hai bộ sưu tập trùng tên vẫn lưu được.",
        error_messages={"required": vault.InvalidName.public_message},
    )
    description = forms.CharField(
        label="Mô tả",
        required=False,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="Không bắt buộc, ví dụ: Đọc lại được nhiều lần.",
    )

    class Meta:
        model = Collection
        fields = FORM_FIELDS

    def clean_description(self) -> str:
        try:
            return services.clean_description(self.cleaned_data["description"])
        except services.InvalidCollection as error:
            raise forms.ValidationError(error.public_message) from error


class ItemEntryChoiceField(EntryChoiceField):
    mode = PrivacyMode.PUBLIC

    def label_from_instance(self, obj: Entry) -> str:
        entry = selectors.EntryRef.from_entry(obj)
        return f"{entry.name or '—'} ({entry.kind_label})"

    def to_python(self, value: Any) -> Entry | None:
        try:
            return cast("Entry | None", super().to_python(value))
        except forms.ValidationError:
            # A visible collection is never offered, but gets the same error as the API
            # if it is submitted. A hidden, trashed or malformed id stays an invalid choice.
            try:
                entry = vault_reads.get_entry(UUID(str(value)), mode=self.mode)
                services.check_item_entry(entry)
            except ValueError, vault_reads.EntryNotFound:
                pass
            except services.NestedCollection as error:
                raise forms.ValidationError(error.public_message) from None
            raise


class ItemForm(ItemFormBase):
    rank = forms.IntegerField(
        label="Thứ tự",
        required=False,
        error_messages={"invalid": services.InvalidItemPosition.public_message},
    )
    entry = ItemEntryChoiceField(
        queryset=None,
        label="Mục",
        help_text="Mục cần có sẵn trong module của nó, ví dụ thêm truyện ở Truyện → Thêm.",
    )
    note = forms.CharField(
        label="Ghi chú",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
        help_text="Không bắt buộc, ví dụ: Hay nhất phần 2.",
    )

    class Meta:
        model = CollectionItem
        fields = ("rank", "entry", "note")

    def clean_rank(self) -> int | None:
        rank = self.cleaned_data["rank"]
        try:
            return None if rank is None else services.check_rank(rank)
        except services.InvalidItemPosition as error:
            raise forms.ValidationError(error.public_message) from error

    def clean_note(self) -> str:
        try:
            return services.clean_item_note(self.cleaned_data["note"])
        except services.InvalidItemNote as error:
            raise forms.ValidationError(error.public_message) from error


def _snapshot(items: Iterable[CollectionItem]) -> str:
    # The fingerprint also catches changes to notes or order that keep the same IDs.
    revisions = ",".join(f"{item.pk}:{item.rev}" for item in items)
    return sha256(revisions.encode()).hexdigest()


class ItemFormSet(ItemFormSetBase):
    def __init__(self, *args: Any, mode: PrivacyMode, **kwargs: Any) -> None:
        self.mode = mode
        super().__init__(*args, **kwargs)

    @classmethod
    def get_default_prefix(cls) -> str:
        return "items"

    @cached_property
    def management_form(self) -> ManagementForm:
        form = super().management_form
        form.fields[ITEM_SNAPSHOT] = forms.CharField(widget=forms.HiddenInput)
        if not self.is_bound:
            form.initial[ITEM_SNAPSHOT] = _snapshot(self.get_queryset())
        return form

    @cached_property
    def entry_choices(self) -> list[tuple[UUID, str]]:
        field = cast("ItemEntryChoiceField", ItemForm.base_fields["entry"])
        return [
            (entry.pk, field.label_from_instance(entry))
            for entry in selectors.addable_entries(mode=self.mode)
        ]

    @cached_property
    def old_ranks(self) -> dict[UUID, int]:
        return {item.pk: rank for rank, item in enumerate(self.get_queryset(), start=1)}

    def add_fields(self, form: forms.ModelForm[CollectionItem], index: int | None) -> None:
        super().add_fields(form, index)
        field = cast("ItemEntryChoiceField", form.fields["entry"])
        field.mode = self.mode
        field.queryset = selectors.addable_entry_rows(mode=self.mode)
        if form.instance._state.adding:
            field.choices = [("", "---------"), *self.entry_choices]
        else:
            field.disabled = True
            field.choices = [
                (key, label) for key, label in self.entry_choices if key == form.instance.entry_id
            ]
            form.initial["rank"] = self.old_ranks[form.instance.pk]
        form.fields["DELETE"].label = "Xóa"
        form.fields["DELETE"].widget.attrs["aria-label"] = "Xóa"

    def check_snapshot(self, current: Iterable[CollectionItem]) -> None:
        if self.data.get(self.add_prefix(ITEM_SNAPSHOT)) != _snapshot(current):
            raise services.ItemsChanged

    def clean(self) -> None:
        try:
            self.check_snapshot(self.get_queryset())
            submitted = [form.instance.pk for form in self.initial_forms]
            if len(submitted) != len(self.old_ranks) or set(submitted) != self.old_ranks.keys():
                raise services.ItemsChanged
        except services.ItemsChanged as error:
            raise forms.ValidationError(error.public_message) from error

        # A saved row owns its entry unless it is marked for deletion. Check it before
        # any new row, regardless of where another browser tab placed its fields.
        seen: set[UUID] = set()
        for form in self.kept_forms():
            entry = form.cleaned_data.get("entry")
            if entry is None:
                continue
            if entry.pk in seen:
                form.add_error("entry", services.DuplicateCollectionItem.public_message)
            seen.add(entry.pk)
        super().clean()

    def kept_forms(self) -> Iterator[forms.ModelForm[CollectionItem]]:
        for form in self.forms:
            if form.cleaned_data and not form.cleaned_data.get("DELETE"):
                yield form


class ItemInline(InlineBase):
    model = CollectionItem
    fk_name = "collection"
    form = ItemForm
    formset = ItemFormSet
    fields = ("rank", "entry", "note")
    verbose_name_plural = "Các mục"
    extra = 3
    template = "collection/item_inline.html"
    description = (
        "Thêm mục ở dòng trống. Đổi thứ tự bằng cách gõ số: mục gõ 1 lên đầu. "
        "Để trống Thứ tự: mục mới đứng cuối."
    )

    def get_queryset(self, request: HttpRequest) -> QuerySet[CollectionItem]:
        return selectors.item_rows(mode=request_mode(request))


@admin.register(Collection)
class CollectionAdmin(EntryAdminMixin, AdminBase):
    form = CollectionForm
    fields = FORM_FIELDS
    inlines = (ItemInline,)
    list_display = ("title", "item_count", "tag_names", "star", "updated")
    list_filter = (TagFilter, "favorite")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Collection]:
        return selectors.list_collections(mode=request_mode(request))

    def get_form(
        self,
        request: HttpRequest,
        obj: Collection | None = None,
        change: bool = False,
        **kwargs: Any,
    ) -> type[CollectionForm]:
        form = cast("type[CollectionForm]", super().get_form(request, obj, change=change, **kwargs))
        form.mode = request_mode(request)
        return form

    def get_formset_kwargs(
        self, request: HttpRequest, obj: Collection, inline: Any, prefix: str
    ) -> dict[str, Any]:
        return {
            **super().get_formset_kwargs(request, obj, inline, prefix),
            "mode": request_mode(request),
        }

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        page = super().get_changelist_instance(request)
        rows: QuerySet[Collection] = page.result_list
        tags = vault_reads.tags_by_entry(rows, mode=request_mode(request))
        for row in rows:
            setattr(row, TAG_NAMES, ", ".join(tags.get(row.pk, [])))
        return page

    @admin.display(description="Tên")
    def title(self, obj: Collection) -> str:
        return self.primary_name(obj)

    @admin.display(description="Số mục")
    def item_count(self, obj: Collection) -> int:
        return obj.item_count

    @admin.display(description="Tag")
    def tag_names(self, obj: Collection) -> str:
        return str(getattr(obj, TAG_NAMES, ""))

    @admin.display(description="★", empty_value="")
    def star(self, obj: Collection) -> str:
        return "★" if obj.favorite else ""

    @admin.display(description="Cập nhật")
    def updated(self, obj: Collection) -> str:
        return timezone.localtime(obj.updated_at).strftime("%d/%m/%Y %H:%M")

    def save_model(self, request: HttpRequest, obj: Collection, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        if change:
            saved = services.update_collection(
                obj.pk,
                mode=mode,
                now=now,
                changes={"description": data["description"]},
            )
            self.save_entry_extras(request, saved, form)
            self.save_sensitivity(request, saved, form)
        else:
            saved = services.create_collection(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                description=data["description"],
                nsfw=data["nsfw"],
                sensitivity_override=data["sensitivity_override"] or None,
            )
            self.save_entry_extras(request, saved, form)
        obj.pk = saved.pk

    def save_formset(
        self, request: HttpRequest, form: Any, formset: ItemFormSet, change: bool
    ) -> None:
        collection_id, mode = form.instance.pk, request_mode(request)
        formset.check_snapshot(selectors.items_in_order(collection_id, mode=mode))
        # Django reads these lists for its admin change history. Keep all actual writes in
        # the collection services, including inserts and deletes that would bypass outbox.
        formset.new_objects = []
        formset.changed_objects = []
        formset.deleted_objects = []
        for removed in formset.deleted_forms:
            if not removed.instance._state.adding:
                services.remove_item(removed.instance.pk, mode=mode)
                formset.deleted_objects.append(removed.instance)

        rows: list[services.TypedRow] = []
        for kept in formset.kept_forms():
            item = kept.instance
            old_rank = formset.old_ranks.get(item.pk)
            data = kept.cleaned_data
            if old_rank is None:
                item = services.add_item(
                    collection_id,
                    mode=mode,
                    entry_id=data["entry"].pk,
                    note=data["note"],
                )
                formset.new_objects.append(item)
            elif kept.has_changed():
                if "note" in kept.changed_data:
                    services.update_item(item.pk, mode=mode, changes={"note": data["note"]})
                formset.changed_objects.append((item, kept.changed_data))
            rows.append(services.TypedRow(item.pk, data["rank"], old_rank))
        order = cast("list[UUID]", services.order_by_typed_numbers(rows))
        services.reorder_items(collection_id, mode=mode, item_ids=order)

    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        try:
            return super().change_view(request, object_id, form_url, extra_context)
        except services.ItemsChanged as error:
            messages.error(request, error.public_message)
            return HttpResponseRedirect(request.path)
