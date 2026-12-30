"""Admin for tag groups, tags, reference lists and the outbox. Every list, picker and page
reads what the mode may see (docs/privacy.md → Django admin).

Every write goes through `vault.services` (AGENTS.md hard rule 4): forms validate names
with the service rules, and save/delete call the services.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect

from apps.vault import services
from apps.vault.admin_arcs import WorkArcAdmin
from apps.vault.admin_filters import RecordTypeFilter
from apps.vault.admin_kit import (
    FormModeMixin,
    StaleDeleteMixin,
    StaleFormMixin,
    number_formfield,
)
from apps.vault.models import (
    TAG_ENTITY,
    TAG_GROUP_POSITION_MESSAGE,
    Country,
    Currency,
    Language,
    SyncChange,
    Tag,
    TagGroup,
    WorkArc,
)
from apps.vault.selectors import (
    ReferenceList,
    group_rows,
    list_changes,
    record_label,
    tag_rows,
    used_tags_or_groups,
)
from shared.admin_names import RecordNameMixin
from shared.privacy import PrivacyMode, request_mode

# ModelForm and ModelAdmin are generic only in the type stubs, not at runtime.
if TYPE_CHECKING:
    GroupFormBase = forms.ModelForm[TagGroup]
    TagFormBase = forms.ModelForm[Tag]
    GroupAdminBase = admin.ModelAdmin[TagGroup]
    TagAdminBase = admin.ModelAdmin[Tag]
    GroupChoiceBase = forms.ModelChoiceField[TagGroup]
else:
    GroupFormBase = TagFormBase = forms.ModelForm
    GroupAdminBase = TagAdminBase = admin.ModelAdmin
    GroupChoiceBase = forms.ModelChoiceField


class GroupChoiceField(GroupChoiceBase):
    """Group choices labelled with names (`TagGroup.__str__` is the id)."""

    def label_from_instance(self, obj: TagGroup) -> str:
        return obj.name


class GroupFilter(admin.RelatedFieldListFilter):
    """Filter tags by group, labelled with group names (`TagGroup.__str__` is the id)."""

    def field_choices(self, field: Any, request: HttpRequest, model_admin: Any) -> list[Any]:
        return list(group_rows(mode=request_mode(request)).values_list("pk", "name"))


class TagGroupForm(GroupFormBase):
    class Meta:
        model = TagGroup
        fields = ["name", "single_choice", "position"]
        # A name may sit only on NSFW entries: keep it out of the browser's form history.
        widgets = {"name": forms.TextInput(attrs={"autocomplete": "off"})}
        formfield_callback = number_formfield  # `position`
        error_messages = {
            "position": dict.fromkeys(
                ("required", "invalid", "min_value", "max_value"), TAG_GROUP_POSITION_MESSAGE
            )
        }

    mode = PrivacyMode.PUBLIC  # set per request by the admin's get_form (fail-closed)

    def clean_name(self) -> str:
        try:
            return services.clean_group_name(
                self.cleaned_data["name"], mode=self.mode, exclude_id=self.instance.pk
            )
        except (services.DuplicateTagName, services.InvalidTagName) as error:
            raise forms.ValidationError(error.public_message) from None

    def clean_single_choice(self) -> bool:
        single_choice: bool = self.cleaned_data["single_choice"]
        # Same condition as services.update_group: only when switching it on.
        if (
            single_choice
            and not self.instance._state.adding
            and not self.instance.single_choice
            and services.group_has_multi_tag_entries(self.instance.pk, mode=self.mode)
        ):
            raise forms.ValidationError(services.GroupHasMultiTagEntries.public_message)
        return single_choice


class TagForm(TagFormBase):
    class Meta:
        model = Tag
        fields = ["group", "name"]
        widgets = {"name": forms.TextInput(attrs={"autocomplete": "off"})}
        field_classes = {"group": GroupChoiceField}

    mode = PrivacyMode.PUBLIC  # set per request by the admin's get_form (fail-closed)

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        # On edit the group is read-only, so it is not in the form data.
        group = cleaned.get("group") or (self.instance.group if self.instance.group_id else None)
        if group is not None and "name" in cleaned:
            try:
                cleaned["name"] = services.clean_tag_name(
                    group.pk, cleaned["name"], mode=self.mode, exclude_id=self.instance.pk
                )
            except (services.DuplicateTagName, services.InvalidTagName) as error:
                self.add_error("name", forms.ValidationError(error.public_message))
        return cleaned


@admin.register(TagGroup)
class TagGroupAdmin(StaleDeleteMixin, StaleFormMixin, FormModeMixin, GroupAdminBase):
    form = TagGroupForm

    list_display = ["name", "single_choice", "position"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[TagGroup]:
        return group_rows(mode=request_mode(request))

    def record_name(self, obj: TagGroup) -> str:
        return obj.name

    def save_model(self, request: HttpRequest, obj: TagGroup, form: Any, change: bool) -> None:
        data = form.cleaned_data
        if change:
            saved = services.update_group(
                obj.pk, mode=request_mode(request), name=data["name"],
                single_choice=data["single_choice"], position=data["position"],
            )  # fmt: skip
        else:
            saved = services.create_group(
                mode=request_mode(request), name=data["name"],
                single_choice=data["single_choice"], position=data["position"],
            )  # fmt: skip
        obj.pk, obj.name, obj.normalized = saved.pk, saved.name, saved.normalized

    def has_delete_permission(self, request: HttpRequest, obj: TagGroup | None = None) -> bool:
        # A group that still has tags cannot be deleted (services.GroupNotEmpty).
        return obj is None or not obj.tags.exists()

    def delete_view(
        self, request: HttpRequest, object_id: str, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        if super().has_delete_permission(request):
            group = self.get_object(request, unquote(object_id))
            if group is not None and not self.has_delete_permission(request, group):
                self.message_user(request, services.GroupNotEmpty.public_message, messages.ERROR)
                return redirect("admin:vault_taggroup_change", group.pk)
        return super().delete_view(request, object_id, extra_context)

    def get_deleted_objects(
        self, objs: Sequence[TagGroup] | QuerySet[TagGroup], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        # The fixed reason, never the tags in the way: some may sit only on NSFW entries.
        groups = list(objs)
        in_use = any(group.tags.exists() for group in groups)
        protected = [services.GroupNotEmpty.public_message] if in_use else []
        return [group.name for group in groups], {}, set(), protected

    def delete_model(self, request: HttpRequest, obj: TagGroup) -> None:
        services.delete_group(obj.pk, mode=request_mode(request))

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[TagGroup]) -> None:
        # Django's bulk delete asks has_delete_permission per selected group first, so a
        # group with tags never reaches here; the service still refuses it if one does.
        for group in queryset:
            services.delete_group(group.pk, mode=request_mode(request))


@admin.register(Tag)
class TagAdmin(StaleDeleteMixin, StaleFormMixin, FormModeMixin, TagAdminBase):
    form = TagForm

    list_display = ["name", "group_name"]
    list_filter = [("group", GroupFilter)]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Tag]:
        return tag_rows(mode=request_mode(request)).select_related("group")

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any] | None:
        kwargs["queryset"] = group_rows(mode=request_mode(request))  # `group`, the only one
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_deleted_objects(
        self, objs: Sequence[Tag] | QuerySet[Tag], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        # The tags alone: Django would list each link to an entry, NSFW ones too.
        return [f"{tag.group.name}: {tag.name}" for tag in objs], {}, set(), []

    @admin.display(description="nhóm", ordering="group__position")
    def group_name(self, obj: Tag) -> str:
        return obj.group.name

    def record_name(self, obj: Tag) -> str:
        return obj.name

    def get_readonly_fields(self, request: HttpRequest, obj: Tag | None = None) -> list[str]:
        return ["group_name"] if obj is not None else []  # a tag stays in its group

    def get_fields(self, request: HttpRequest, obj: Tag | None = None) -> tuple[str, ...]:
        return ("group_name", "name") if obj is not None else ("group", "name")

    def save_model(self, request: HttpRequest, obj: Tag, form: Any, change: bool) -> None:
        data = form.cleaned_data
        if change:
            saved = services.rename_tag(obj.pk, mode=request_mode(request), name=data["name"])
        else:
            saved = services.create_tag(
                data["group"].pk, mode=request_mode(request), name=data["name"]
            )
        obj.pk, obj.name, obj.normalized = saved.pk, saved.name, saved.normalized

    def delete_model(self, request: HttpRequest, obj: Tag) -> None:
        services.delete_tag(obj.pk, mode=request_mode(request))

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Tag]) -> None:
        mode = request_mode(request)
        tags = list(queryset)
        used = used_tags_or_groups(TAG_ENTITY, [tag.pk for tag in tags], mode=mode)
        # Delete tags no visible entry has first: a group renamed on the other machine shows in
        # PUBLIC mode only through a used tag, so deleting the used one first would hide the rest.
        for tag in sorted(tags, key=lambda tag: tag.pk in used):
            services.delete_tag(tag.pk, mode=mode)


# --- reference data (docs/modules/vault.md → Slice 8) ---------------------------------


class ReferenceForm(forms.ModelForm):  # type: ignore[type-arg]
    def clean_name_vi(self) -> str:
        return self._clean_name("name_vi")

    def clean_name_en(self) -> str:
        return self._clean_name("name_en")

    def _clean_name(self, field: str) -> str:
        try:
            return services.clean_reference_name(self.cleaned_data[field])
        except services.InvalidReferenceName:
            raise forms.ValidationError(services.InvalidReferenceName.public_message) from None


class ReferenceAdmin(StaleFormMixin, admin.ModelAdmin):  # type: ignore[type-arg]
    """Rename and mark common through the services; codes come from the standard."""

    kind: ReferenceList
    form = ReferenceForm
    list_display = ["code", "name_vi", "name_en", "common"]
    list_filter = ["common"]
    search_fields = ["code", "name_vi", "name_en"]  # public data, not owner records
    fields = ["code", "name_vi", "name_en", "common"]
    readonly_fields = ["code"]

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False  # rows come from reference_data.json

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False  # modules point at rows (PROTECT); a standard row never goes away

    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        data = form.cleaned_data
        mode = request_mode(request)
        services.rename_reference(
            self.kind, obj.pk, mode=mode, name_vi=data["name_vi"], name_en=data["name_en"]
        )
        saved = services.set_reference_common(self.kind, obj.pk, mode=mode, common=data["common"])
        obj.name_vi, obj.name_en, obj.common = saved.name_vi, saved.name_en, saved.common


@admin.register(Country)
class CountryAdmin(ReferenceAdmin):
    kind = ReferenceList.COUNTRY
    list_display = ["code", "alpha3", "name_vi", "name_en", "common"]
    fields = ["code", "alpha3", "name_vi", "name_en", "common"]
    readonly_fields = ["code", "alpha3"]


@admin.register(Language)
class LanguageAdmin(ReferenceAdmin):
    kind = ReferenceList.LANGUAGE


@admin.register(Currency)
class CurrencyAdmin(ReferenceAdmin):
    kind = ReferenceList.CURRENCY
    list_display = ["code", "symbol", "minor_units", "name_vi", "name_en", "common"]
    fields = ["code", "symbol", "minor_units", "name_vi", "name_en", "common"]
    readonly_fields = ["code", "symbol", "minor_units"]


# --- the outbox (docs/modules/sync.md → Slice 1) ----------------------------------------


@admin.register(SyncChange)
class SyncChangeAdmin(RecordNameMixin, admin.ModelAdmin):  # type: ignore[type-arg]
    """Hộp thư đi, read-only: what kind of record, its id, what happened, when, sent.
    Ids only, never a title (the change holds none)."""

    list_display = ["record", "entity_id", "action", "created_at", "sent_at"]
    list_filter = [RecordTypeFilter, "operation"]
    readonly_fields = ["record", "action"]
    fields = ["record", "entity_id", "action", "base_rev", "rev", "created_at", "sent_at", "bundle"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[SyncChange]:
        return list_changes(mode=request_mode(request))

    @admin.display(description="loại bản ghi", ordering="entity")
    def record(self, obj: SyncChange) -> str:
        return record_label(obj.entity)

    def record_name(self, obj: SyncChange) -> str:
        return self.record(obj)

    @admin.display(description="thay đổi", ordering="operation")
    def action(self, obj: SyncChange) -> str:
        return obj.get_operation_display()

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


admin.site.register(WorkArc, WorkArcAdmin)
