"""Edit entry fields and all items in a single admin transaction."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from hashlib import sha256
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.contrib.admin.views.main import ChangeList
from django.db.models import Model, QuerySet
from django.forms.formsets import ManagementForm
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property

from apps.collection import selectors, services
from apps.collection.forms import (
    CONDITION_FIELDS,
    FILLING_FIELD,
    FILLING_LABEL,
    FORM_FIELDS,
    CollectionForm,
    FilledCollectionForm,
    Filling,
    NewCollectionForm,
)
from apps.collection.models import Collection, CollectionItem
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import (
    EntryAdminMixin,
    EntryKindChoiceField,
    TagFilter,
    WholeNumberField,
)
from apps.vault.models import Entry, NameLanguage
from shared.clock import local_text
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

ITEM_SNAPSHOT = "ITEM_SNAPSHOT"
FILLED_SHOWN = 200  # rows of the list of a collection that fills itself
TAG_LEFT_OUT = "Lưu điều kiện mới thì tag không thấy bị bỏ ra, danh sách có thể rộng hơn."


class ItemEntryChoiceField(EntryKindChoiceField):
    """Reads any entry this mode sees, so one the list does not offer (another collection,
    an entry of the other mark) gets the error of the API. A hidden, trashed or malformed
    id stays an invalid choice."""

    nsfw = False  # the mark of the collection

    def to_python(self, value: Any) -> Entry | None:
        entry = cast("Entry | None", super().to_python(value))
        if entry is not None:
            try:
                services.check_item_entry(entry, nsfw=self.nsfw)
            except vault_reads.VaultError as error:
                raise forms.ValidationError(error.public_message) from error
        return entry


class ItemForm(ItemFormBase):
    rank = WholeNumberField(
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

    def validate_constraints(self) -> None:
        """The formset checks duplicates after planned deletions against its snapshot.

        The add service and the database enforce uniqueness when the item is written.
        """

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
    def __init__(self, *args: Any, mode: PrivacyMode, fills_itself: bool, **kwargs: Any) -> None:
        self.mode = mode
        self.fills_itself = fills_itself  # chosen on the page of a new collection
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
        # The box on the page of a new collection can still change, so it offers both marks.
        adding = self.instance._state.adding
        return [
            (entry.pk, field.label_from_instance(entry))
            for entry in selectors.addable_entries(
                mode=self.mode, nsfw=None if adding else self.instance.nsfw
            )
        ]

    @cached_property
    def old_ranks(self) -> dict[UUID, int]:
        return {item.pk: rank for rank, item in enumerate(self.get_queryset(), start=1)}

    def add_fields(self, form: forms.ModelForm[CollectionItem], index: int | None) -> None:
        super().add_fields(form, index)
        field = cast("ItemEntryChoiceField", form.fields["entry"])
        field.nsfw = self.instance.nsfw  # the box on the form, when one was sent
        field.queryset = vault_reads.list_entries(mode=self.mode)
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

    def clean(self) -> None:
        if self.fills_itself:
            if any(form.has_changed() for form in self.forms):
                raise forms.ValidationError(services.FillsItself.public_message)
            return
        # The admin POST holds the SQLite write lock from validation through saving.
        submitted_snapshot = self.data.get(self.add_prefix(ITEM_SNAPSHOT))
        submitted = [form.instance.pk for form in self.initial_forms]
        if (
            submitted_snapshot != _snapshot(self.get_queryset())
            or len(submitted) != len(self.old_ranks)
            or set(submitted) != self.old_ranks.keys()
        ):
            raise forms.ValidationError(services.ItemsChanged.public_message)

        # A saved row owns its entry unless it is marked for deletion. Check it before
        # any new row, regardless of where another browser tab placed its fields.
        # Django's uniqueness pass can include deleted rows when a different row has
        # errors, so check the kept rows here even when the formset is invalid.
        seen: set[UUID] = set()
        for form in self.kept_forms():
            entry = form.cleaned_data.get("entry")
            if entry is None:
                continue
            if entry.pk in seen:
                form.add_error("entry", services.DuplicateCollectionItem.public_message)
            seen.add(entry.pk)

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


def _filled_list(collection: Collection, *, mode: PrivacyMode) -> dict[str, Any]:
    """The read-only list of a collection that fills itself (`collection/change_form.html`)."""
    items = selectors.list_items(collection.pk, mode=mode)
    return {
        "problem": selectors.rule_problem(collection, mode=mode),
        "rows": [
            {
                "rank": item.rank,
                "url": reverse(
                    f"admin:{item.entry.kind.replace('.', '_')}_change", args=[item.entry.id]
                ),
                "name": item.entry.name or "—",
                "kind_label": item.entry.kind_label,
            }
            for item in items[:FILLED_SHOWN]
        ],
        "more": max(len(items) - FILLED_SHOWN, 0),
    }


@admin.register(Collection)
class CollectionAdmin(EntryAdminMixin, AdminBase):
    form = CollectionForm
    fields = FORM_FIELDS
    change_form_template = "collection/change_form.html"
    inlines = (ItemInline,)
    list_display = ("title", "item_count", "tag_names", "star", "updated")
    list_filter = (TagFilter, "favorite")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Collection]:
        return selectors.list_collections(mode=request_mode(request))

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        page = super().get_changelist_instance(request)
        for row in page.result_list:  # the rows of this page only; read already, for their tags
            row.item_count = selectors.count_items(row, mode=request_mode(request))
        return page

    def get_form(
        self, request: HttpRequest, obj: Any = None, change: bool = False, **kwargs: Any
    ) -> Any:
        if obj is None:
            kwargs["form"] = NewCollectionForm
        elif obj.rule is not None:
            kwargs["form"] = FilledCollectionForm
        return super().get_form(request, obj, change=change, **kwargs)

    def get_readonly_fields(self, request: HttpRequest, obj: Collection | None = None) -> Any:
        return () if obj is None else ("filling_chosen",)

    def get_fieldsets(self, request: HttpRequest, obj: Collection | None = None) -> Any:
        """How it is filled, a choice only on the add page, after the boxes of every entry;
        then the conditions, but for one filled by hand."""
        *before, (title, options) = super().get_fieldsets(request, obj)
        filling = FILLING_FIELD if obj is None else "filling_chosen"
        fieldsets = [*before, (title, {**options, "fields": (*options["fields"], filling)})]
        if obj is None or obj.rule is not None:
            conditions: dict[str, Any] = {
                "fields": tuple(CONDITION_FIELDS.values()),
                "classes": ("filled-conditions",),  # for `collection/filling.js`
            }
            if obj is not None and self._misses_a_tag(request, obj):
                conditions["description"] = TAG_LEFT_OUT
            fieldsets.append(("Điều kiện", conditions))
        return fieldsets

    @staticmethod
    def _misses_a_tag(request: HttpRequest, obj: Collection) -> bool:
        problem = selectors.rule_problem(obj, mode=request_mode(request))
        return problem == selectors.RULE_TAG_NOT_SEEN

    @admin.display(description=FILLING_LABEL)
    def filling_chosen(self, obj: Collection) -> str:
        return str((Filling.BY_HAND if obj.rule is None else Filling.BY_CONDITIONS).label)

    def render_change_form(
        self, request: HttpRequest, context: dict[str, Any], add: bool = False,
        change: bool = False, form_url: str = "", obj: Any = None,
    ) -> Any:  # fmt: skip
        if obj is not None and obj.rule is not None:
            context["filled_list"] = _filled_list(obj, mode=request_mode(request))
        return super().render_change_form(request, context, add, change, form_url, obj)

    def get_inlines(self, request: HttpRequest, obj: Collection | None) -> Any:
        """A self-filling collection has no item to put in, take out or move."""
        filled = obj is not None and obj.rule is not None
        return () if filled else super().get_inlines(request, obj)

    def stale_token_rows(self, request: HttpRequest, obj: Collection) -> Iterable[Model]:
        mode = request_mode(request)
        # The tags of the conditions too: one seen only since the page opened had no box there,
        # and would be taken for one just unticked.
        tags = selectors.rule_tags(obj.rule, mode=mode)
        return (obj, *selectors.items_in_order(obj.pk, mode=mode), *tags)

    def get_formset_kwargs(
        self, request: HttpRequest, obj: Collection, inline: Any, prefix: str
    ) -> dict[str, Any]:
        chosen = request.POST.get(FILLING_FIELD) if obj._state.adding else None
        return {
            **super().get_formset_kwargs(request, obj, inline, prefix),
            "mode": request_mode(request),
            "fills_itself": chosen == Filling.BY_CONDITIONS,
        }

    @admin.display(description="Tên")
    def title(self, obj: Collection) -> str:
        return self.primary_name(obj)

    @admin.display(description="Số mục")
    def item_count(self, obj: Collection) -> int:
        return obj.item_count

    @admin.display(description="Cập nhật")
    def updated(self, obj: Collection) -> str:
        return local_text(obj.updated_at, zone=timezone.get_current_timezone())

    def update_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Collection:
        changes: dict[str, object] = {"description": form.cleaned_data["description"]}
        if form.new_rule is not None:
            changes["rule"] = form.new_rule
        return services.update_collection(obj.pk, mode=mode, now=vault.clock.now(), changes=changes)

    def create_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Collection:
        data = form.cleaned_data
        return services.create_collection(
            mode=mode,
            now=vault.clock.now(),
            names=[vault.NewName(data["name"], NameLanguage.VI)],
            description=data["description"],
            nsfw=data.get("nsfw", False),
            rule=form.new_rule,
        )

    def save_formset(
        self, request: HttpRequest, form: Any, formset: ItemFormSet, change: bool
    ) -> None:
        collection_id, mode = form.instance.pk, request_mode(request)
        # Django reads these lists for its admin change history. Keep all actual writes in
        # the collection services, including inserts and deletes that would bypass outbox.
        formset.new_objects = []
        formset.changed_objects = []
        formset.deleted_objects = []
        if formset.fills_itself:
            return  # `ItemFormSet.clean` refused any row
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
