"""What every module's entry admin shares (docs/modules/people.md → API): the
primary-name field when adding, the name column, the NSFW box, and deleting by moving to
the trash. Extracted when people made the third copy.

The architecture test lists the shared pieces other apps may import (ADR-0005).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, cast
from urllib.parse import urlencode
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.contrib.admin import helpers as admin_helpers
from django.contrib.admin.actions import delete_selected as django_delete_selected
from django.contrib.admin.exceptions import DisallowedModelAdminLookup
from django.contrib.admin.options import IS_POPUP_VAR
from django.contrib.admin.utils import flatten_fieldsets, unquote
from django.contrib.admin.views.main import ChangeList
from django.contrib.admin.widgets import AdminDateWidget
from django.db import models, transaction
from django.db.models import Model, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy

from apps.vault import delete_guards, entry_boxes, selectors, services
from apps.vault.kinds import can_be_nsfw
from apps.vault.models import NAME_MAX_LENGTH, Entry
from apps.vault.selectors import PRIMARY_NAME
from apps.vault.selectors import api_address as api_address
from apps.vault.selectors import record_token as record_token
from shared.admin_names import RecordNameMixin
from shared.privacy import PrivacyMode, handle_as_public, request_mode

if TYPE_CHECKING:
    FormBase = forms.ModelForm[Any]
    _EntryAdminBase = admin.ModelAdmin[Any]
else:
    FormBase = forms.ModelForm
    _EntryAdminBase = object

NSFW_FIELD = "nsfw"
# 1.000 and 20.000: a whole number written with its thousands never starts with 0.
_THOUSANDS = re.compile(r"[+-]?[1-9]\d{0,2}(?:\.\d{3})+")
_OTHER_NAMES_HELP = "Tên khác thêm sau."
TAG_NAMES = "pv_tag_names"
STALE_CHECK_FIELD = "pv_state"
STALE_FORM_MESSAGE = (
    "Mục này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa lưu gì. Mở lại mục này ở tab mới để xem bản mới nhất, chép phần vừa sửa "
    "sang đó rồi lưu."
)
STALE_DELETE_MESSAGE = (
    "Mục này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang xóa mở ra, "
    "nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi bấm Xóa lần nữa nếu vẫn muốn xóa."
)
STALE_BULK_DELETE_MESSAGE = (
    "Có mục đã chọn đã thay đổi hoặc không còn (đồng bộ hoặc tab khác) sau khi trang xóa mở ra, "
    "nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi xác nhận lần nữa nếu vẫn muốn xóa."
)
BULK_GONE_MESSAGE = "Các mục đã chọn không còn nữa, nên không có gì để xóa."
BULK_DELETE_MAX = 1000
BULK_TOO_MANY_MESSAGE = (
    "Mỗi lần xóa được tối đa 1.000 mục, nên chưa xóa gì. Chọn ít hơn rồi làm lại."
)
PAGE_MODE_FIELD = "pv_mode"
PAGE_CLOSED_MESSAGE = "Phần NSFW đã đóng trước khi lưu, nên chưa lưu gì. Nhập PIN rồi làm lại."
FILTER_GONE_MESSAGE = "Bộ lọc này không dùng được nữa nên chưa làm gì. Chọn lại rồi làm lại."


class NumberBox(forms.TextInput):
    """The one box for a number. From a browser's number box, a text it cannot read as a number
    arrives as nothing, which clears the stored one; this box sends what was typed, for the
    server to refuse. `inputmode="decimal"` is for a number with decimals."""

    def __init__(self, attrs: dict[str, Any] | None = None, *, inputmode: str = "numeric") -> None:
        super().__init__({"inputmode": inputmode, "autocomplete": "off", **(attrs or {})})


class WholeNumberField(forms.IntegerField):
    """The one field for a whole number. Django's drops a trailing ".000", so "1.000" would be
    saved as 1: here dots between groups of three mean thousands, as the app's messages write
    them, and any other dot is refused."""

    widget = NumberBox

    def to_python(self, value: Any) -> int | None:
        if isinstance(value, str) and "." in value:
            text = value.strip()
            if _THOUSANDS.fullmatch(text) is None:
                raise forms.ValidationError(self.error_messages["invalid"], code="invalid")
            value = text.replace(".", "")
        return super().to_python(value)


def number_formfield(db_field: models.Field[Any, Any], **kwargs: Any) -> forms.Field | None:
    """`Meta.formfield_callback` of a model form that takes a number from its model, so that the
    form class holds the shared field too. An admin passes its own callback instead, which
    `StaleFormMixin.formfield_overrides` covers."""
    if isinstance(db_field, models.IntegerField) and not db_field.choices:
        kwargs.setdefault("form_class", WholeNumberField)
    return db_field.formfield(**kwargs)


class DateBox(AdminDateWidget):
    """The one box for a date: a click on it opens the calendar of Django's admin, and a date can
    be typed too. How it is read and shown: `config/formats/vi/formats.py`."""

    def __init__(self, attrs: dict[str, Any] | None = None) -> None:
        super().__init__({"autocomplete": "off", **(attrs or {})})

    class Media:
        js = ("vault/date-box.js",)  # beside the calendar's own files


def pin_page(request: HttpRequest, *, back_to: str | None = None) -> HttpResponseRedirect:
    """To the PIN page, and from there back to this address, or to `back_to`."""
    query = urlencode({"next": back_to or request.path})
    return HttpResponseRedirect(f"{reverse('privacy-unlock')}?{query}")


def check_page_mode(request: HttpRequest, *, back_to: str | None = None) -> HttpResponse | None:
    """Before a posted form is read: compare the mode its page was made in (`PAGE_MODE_FIELD`)
    with the mode now.

    - made with the PIN, now closed: the box or the link the owner set is not in the
      form any more, so nothing is read or saved and the PIN page opens (and leads to
      `back_to` when this address takes only a POST);
    - made without the PIN, now open: handled without it, so a hidden link the page
      showed as empty stays as it is.
    """
    if request.method != "POST" or PAGE_MODE_FIELD not in request.POST:
        return None
    made_in, now = request.POST[PAGE_MODE_FIELD], request_mode(request)
    if made_in == now:
        return None
    if now is PrivacyMode.PRIVATE:
        handle_as_public(request)
    elif made_in == PrivacyMode.PRIVATE:
        messages.warning(request, PAGE_CLOSED_MESSAGE)
        return pin_page(request, back_to=back_to)
    return None


class NamedEntryForm(FormBase):
    """A module's entry form with the primary name, asked only when adding; later names
    go through the vault API. Subclasses set `Meta`; the admin sets the form class's mode."""

    mode = PrivacyMode.PUBLIC
    name = forms.CharField(
        label="Tên",
        max_length=NAME_MAX_LENGTH,
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        help_text=f"Tên chính (tiếng Việt). {_OTHER_NAMES_HELP}",
    )

    def _set_name_example(self, example: str) -> None:
        if "name" in self.fields:
            self.fields["name"].help_text = f"Ví dụ: {example}. {_OTHER_NAMES_HELP}"

    def clean_name(self) -> str:
        name: str = self.cleaned_data.get("name", "")
        if not self.instance._state.adding:
            return name
        return self._validate_name(name)

    @staticmethod
    def _validate_name(name: str) -> str:
        cleaned = name.strip()
        # The service's own name rule (one place), shown as a form error, not a 500.
        if services.normalized_if_valid(cleaned, max_length=NAME_MAX_LENGTH) is None:
            raise forms.ValidationError(services.InvalidName.public_message)
        return cleaned


class TitledEntryForm(NamedEntryForm):
    """Show and validate the primary title on both add and edit."""

    name = forms.CharField(
        label="Tiêu đề",
        widget=forms.TextInput(attrs={"autocomplete": "off", "maxlength": NAME_MAX_LENGTH}),
        error_messages={"required": services.InvalidName.public_message},
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if not self.instance._state.adding:
            self.initial["name"] = getattr(self.instance, PRIMARY_NAME, "") or ""

    def clean_name(self) -> str:
        return self._validate_name(unicodedata.normalize("NFC", self.cleaned_data["name"]))


def entry_tag_choices(*, mode: PrivacyMode) -> list[tuple[str, list[tuple[UUID, str]]]]:
    return [
        (group.name, [(tag.id, tag.name) for tag in group.tags])
        for group in selectors.list_tag_groups(mode=mode)
        if group.tags
    ]


class TaggedEntryForm(TitledEntryForm):
    """Edit the visible tags of a titled entry."""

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
        field = self.fields.get("tags")
        if isinstance(field, forms.MultipleChoiceField):
            field.choices = entry_tag_choices(mode=self.mode)
            if not self.instance._state.adding:
                self.initial.setdefault(
                    "tags",
                    [tag.pk for tag in selectors.list_entry_tags(self.instance.pk, mode=self.mode)],
                )

    def clean_tags(self) -> list[UUID]:
        tag_ids = [UUID(value) for value in self.cleaned_data["tags"]]
        try:
            services.check_tag_choice(tag_ids, mode=self.mode)
        except (services.OneTagPerGroup, selectors.TagNotFound) as error:
            raise forms.ValidationError(error.public_message) from error
        return tag_ids


class TagFilter(admin.SimpleListFilter):
    title = "tag"
    parameter_name = "tag"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [
            (str(tag_id), f"{group} · {name}")
            for group, tags in entry_tag_choices(mode=request_mode(request))
            for tag_id, name in tags
        ]

    def has_output(self) -> bool:
        # Keep an explicitly selected value active even when this mode offers no tags.
        return self.value() is not None or super().has_output()

    def queryset[M: Entry](self, request: HttpRequest, queryset: QuerySet[M]) -> QuerySet[M]:
        value = self.value()
        if value is None:
            return queryset
        try:
            tag_id = UUID(value)
        except ValueError:
            return queryset.none()
        return selectors.entry_rows(queryset, mode=request_mode(request), tag_ids=[tag_id])


class EntryChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    """Pick an entry by its primary name (`__str__` is the id only). The caller passes a
    queryset from its selectors, so only entries this mode sees are offered."""

    def _entry_name(self, obj: Any) -> str:
        return getattr(obj, PRIMARY_NAME, None) or "—"

    def label_from_instance(self, obj: Any) -> str:
        name = self._entry_name(obj)
        return f"{name} (NSFW)" if getattr(obj, "nsfw", False) else name


class EntryKindChoiceField(EntryChoiceField):
    """Show an entry's primary name and kind in pickers shared across modules."""

    def label_from_instance(self, obj: Entry) -> str:
        name = self._entry_name(obj)
        parts = [selectors.kind_label(obj.kind)]
        if obj.nsfw:
            parts.append("NSFW")
        return f"{name} ({', '.join(parts)})"


class StaleFormMixin(RecordNameMixin):
    """What every page that can be edited needs: a hidden token on change forms, so a stale
    save is refused inside the save transaction; the mode the page was made in, so a page
    opened with the PIN is never half saved without it; no filter but the listed ones; and
    `WholeNumberField` (with the admin's classes) and `DateBox` for the numbers and dates Django
    takes from the model."""

    formfield_overrides: ClassVar[dict[type[models.Field[Any, Any]], dict[str, Any]]] = {
        models.IntegerField: {
            "form_class": WholeNumberField,
            "widget": NumberBox({"class": "vIntegerField"}),
        },
        models.BigIntegerField: {
            "form_class": WholeNumberField,
            "widget": NumberBox({"class": "vBigIntegerField"}),
        },
        models.DateField: {"widget": DateBox},
    }

    def stale_token_rows(self, request: HttpRequest, obj: Any) -> Iterable[Model]:
        return (obj,)

    def keep_page_mode(self, request: HttpRequest) -> HttpResponse | None:
        """`check_page_mode` for an add or change form (`admin/change_form.html` sends it)."""
        return check_page_mode(request)

    def changeform_view(
        self, request: HttpRequest, object_id: str | None = None, form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> Any:  # fmt: skip
        refused = self.keep_page_mode(request)
        if refused is not None:
            return refused
        return super().changeform_view(request, object_id, form_url, extra_context)

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        """A filter the page does not offer (the NSFW one, reloaded after the PIN ended)
        leads to the list without filters: one answer, whatever the filter would find. A
        bulk action sent there did nothing, and the list says so."""
        try:
            return super().changelist_view(request, extra_context)
        except DisallowedModelAdminLookup:
            if request.method == "POST":
                messages.warning(request, FILTER_GONE_MESSAGE)
            return HttpResponseRedirect(request.path)

    def lookup_allowed(self, lookup: str, value: str, request: HttpRequest) -> bool:
        """Only the filters the page offers. Django also takes any typed `?field__isnull=0`,
        which would tell whether a hidden link or a hidden credit exists."""
        field = lookup.split("__")[0]
        for listed in (*self.get_list_filter(request), self.date_hierarchy):
            if isinstance(listed, type) and issubclass(listed, admin.SimpleListFilter):
                offered = lookup == listed.parameter_name
            else:
                offered = field == (listed[0] if isinstance(listed, tuple) else listed)
            if offered:
                return super().lookup_allowed(lookup, value, request)
        return False

    def get_fieldsets(self, request: HttpRequest, obj: Any = None) -> Any:
        fieldsets = list(super().get_fieldsets(request, obj))
        if obj is not None and self.has_change_permission(request, obj):
            if fieldsets:
                name, options = fieldsets[-1]
                fields = tuple(options["fields"])
                if STALE_CHECK_FIELD not in fields:
                    fieldsets[-1] = (name, {**options, "fields": (*fields, STALE_CHECK_FIELD)})
            else:
                fieldsets.append((None, {"fields": (STALE_CHECK_FIELD,)}))
        return fieldsets

    def get_form(
        self, request: HttpRequest, obj: Any = None, change: bool = False, **kwargs: Any
    ) -> Any:
        fields = (
            kwargs["fields"]
            if "fields" in kwargs
            else flatten_fieldsets(self.get_fieldsets(request, obj))
        )
        if fields is not None and STALE_CHECK_FIELD in fields:
            kwargs["fields"] = [name for name in fields if name != STALE_CHECK_FIELD]
        base_form: Any = super().get_form(request, obj, change=change, **kwargs)
        if not (change and obj is not None and self.has_change_permission(request, obj)):
            return base_form
        # Read from the row loaded inside the save transaction (IMMEDIATE), never from POST.
        expected_token = record_token(self.stale_token_rows(request, obj))

        class StaleCheckedForm(base_form):  # type: ignore[misc]
            def __init__(self, *args: Any, **form_kwargs: Any) -> None:
                super().__init__(*args, **form_kwargs)
                self.fields[STALE_CHECK_FIELD] = forms.CharField(
                    required=False, widget=forms.HiddenInput, initial=expected_token
                )
                self._stale = False

            def clean(self) -> dict[str, Any]:
                token = self.data.get(self.add_prefix(STALE_CHECK_FIELD))
                if token != expected_token:
                    self._stale = True
                    raise forms.ValidationError(STALE_FORM_MESSAGE)
                return cast("dict[str, Any]", super().clean() or self.cleaned_data)

            def _post_clean(self) -> None:
                if self._stale:
                    return
                super()._post_clean()

        return StaleCheckedForm


if TYPE_CHECKING:
    _StaleDeleteBase = StaleFormMixin
else:
    _StaleDeleteBase = object


class StaleDeleteMixin(_StaleDeleteBase):
    """Put before `StaleFormMixin` on every admin of a record without a trash: carries
    `pv_state` on single and bulk delete confirmation pages and refuses to delete when
    any selected record changed or disappeared meanwhile."""

    actions: Sequence[Any] | None = ("delete_selected",)
    delete_confirmation_template = "vault/delete_confirmation.html"
    delete_selected_confirmation_template = "vault/delete_selected_confirmation.html"

    def _delete_token(self, request: HttpRequest, rows: Iterable[Model]) -> str:
        # Sort by pk so list order never changes the token; include each row itself beside
        # `stale_token_rows` because a child without a rev (follow decision) is identified by pk.
        token_rows = [
            item
            for row in sorted(rows, key=lambda row: str(row.pk))
            for item in (row, *self.stale_token_rows(request, row))
        ]
        return record_token(token_rows)

    def render_delete_form(self, request: HttpRequest, context: dict[str, Any]) -> Any:
        obj = context["object"]
        context[STALE_CHECK_FIELD] = self._delete_token(request, (obj,))
        return super().render_delete_form(request, context)

    def stale_delete_query(self, request: HttpRequest) -> str:
        return ""

    def delete_view(
        self,
        request: HttpRequest,
        object_id: str,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.method != "POST":
            return super().delete_view(request, object_id, extra_context)
        with transaction.atomic():
            obj = self.get_object(request, unquote(object_id))
            if obj is not None and self.has_delete_permission(request, obj):
                expected = self._delete_token(request, (obj,))
                if request.POST.get(STALE_CHECK_FIELD) != expected:
                    messages.warning(request, STALE_DELETE_MESSAGE)
                    opts = self.opts
                    target = reverse(
                        f"admin:{opts.app_label}_{opts.model_name}_change",
                        args=[obj.pk],
                    )
                    query = self.stale_delete_query(request)
                    return HttpResponseRedirect(f"{target}?{query}" if query else target)
            return super().delete_view(request, object_id, extra_context)

    @admin.action(
        permissions=["delete"],
        description=gettext_lazy("Delete selected %(verbose_name_plural)s"),
    )
    def delete_selected(self, request: HttpRequest, queryset: QuerySet[Any]) -> HttpResponse | None:
        with transaction.atomic():
            confirmed = bool(request.POST.get("post"))
            if confirmed:
                # Re-read from the unfiltered admin queryset by posted ids so a record that
                # moved out of a list filter is still seen as changed rather than gone.
                selected = request.POST.getlist(admin_helpers.ACTION_CHECKBOX_NAME)
                target = self.get_queryset(request).filter(pk__in=selected)
            else:
                target = queryset
            target = target[: BULK_DELETE_MAX + 1]
            rows = list(target)
            if not rows:
                messages.warning(request, BULK_GONE_MESSAGE)
                return None
            if len(rows) > BULK_DELETE_MAX:
                messages.warning(request, BULK_TOO_MANY_MESSAGE)
                return None
            expected = self._delete_token(request, rows)
            stale = confirmed and request.POST.get(STALE_CHECK_FIELD) != expected
            if stale:
                unconfirmed = request.POST.copy()
                unconfirmed.pop("post", None)
                request.POST = cast("Any", unconfirmed)
            response: HttpResponse | None = django_delete_selected(self, request, target)
            if isinstance(response, TemplateResponse) and response.context_data is not None:
                refused = bool(
                    response.context_data.get("protected")
                    or response.context_data.get("perms_lacking")
                )
                if stale and not refused:
                    messages.warning(request, STALE_BULK_DELETE_MESSAGE)
                if not refused:
                    response.context_data[STALE_CHECK_FIELD] = expected
            return response


class TrashDeleteMixin(_StaleDeleteBase):
    """Put before `StaleFormMixin` on every admin of a record with a trash: the questions before
    deleting one or several, and the sentence after. The admin's `delete_model` and
    `delete_queryset` do the moving; its `get_deleted_objects` gives the lines and refusals."""

    # A module with actions of its own lists this one too, or Django's takes its place.
    actions: Sequence[Any] | None = ("delete_selected",)
    delete_confirmation_template = "vault/trash_confirmation.html"
    delete_selected_confirmation_template = "vault/trash_selected_confirmation.html"

    def trash_question(self, rows: Sequence[Any]) -> str:
        kind = self.opts.verbose_name
        if len(rows) == 1:
            return f"Bỏ {kind} “{self.record_name(rows[0])}” vào Thùng rác?"
        return f"Bỏ {len(rows)} {kind} này vào Thùng rác?"

    def trashed_message(self, count: int) -> str:
        kind = self.opts.verbose_name
        return f"Đã bỏ {kind if count == 1 else f'{count} {kind}'} vào Thùng rác."

    def render_delete_form(self, request: HttpRequest, context: dict[str, Any]) -> Any:
        context["trash_question"] = self.trash_question([context["object"]])
        return super().render_delete_form(request, context)

    def response_delete(self, request: HttpRequest, obj_display: str, obj_id: Any) -> HttpResponse:
        if IS_POPUP_VAR in request.POST:
            return super().response_delete(request, obj_display, obj_id)
        self.message_user(request, self.trashed_message(1), messages.SUCCESS)
        # Django's way back to the list, with its filters; the record itself is not used.
        return self.response_post_save_change(request, None)

    @admin.action(
        permissions=["delete"],
        description=gettext_lazy("Delete selected %(verbose_name_plural)s"),
    )
    @transaction.atomic
    def delete_selected(self, request: HttpRequest, queryset: QuerySet[Any]) -> HttpResponse | None:
        if not queryset:  # another tab has just trashed them
            messages.warning(request, BULK_GONE_MESSAGE)
            return None
        if request.POST.get("post"):
            *_, protected = self.get_deleted_objects(queryset, request)
            if not protected:
                count = len(queryset)
                self.log_deletions(request, queryset)
                self.delete_queryset(request, queryset)
                self.message_user(request, self.trashed_message(count), messages.SUCCESS)
                return None
        # The question, or the page that says why not: Django's own, which reads the lines itself.
        response: HttpResponse | None = django_delete_selected(self, request, queryset)
        if isinstance(response, TemplateResponse) and response.context_data is not None:
            response.context_data["trash_question"] = self.trash_question(list(queryset))
        return response


class FormModeMixin(_EntryAdminBase):
    def get_form(
        self, request: HttpRequest, obj: Any = None, change: bool = False, **kwargs: Any
    ) -> Any:
        # Django builds a fresh form class per request.
        form: Any = super().get_form(request, obj, change=change, **kwargs)
        form.mode = request_mode(request)
        return form


def _box_line(title: str, content: str) -> Callable[[Entry], str]:
    """A read-only field for Django's form page, whose content is already read."""

    @admin.display(description=title)
    def entry_box(obj: Entry) -> str:
        return content

    return entry_box


def _add_entry_boxes(page: Any, entry: Entry, *, mode: PrivacyMode) -> None:
    """The boxes of `entry_boxes` after the module's own fields, before the NSFW box. Only the
    page (Django's `AdminForm`) gets them, never the form: a save neither reads nor checks them."""
    lines = [
        _box_line(box.title, content)
        for box in entry_boxes.boxes()
        if (content := box.read(entry, mode)) is not None
    ]
    *before, (title, options) = page.fieldsets
    fields = list(options["fields"])
    at = fields.index(NSFW_FIELD) if NSFW_FIELD in fields else len(fields)
    fields[at:at] = lines
    page.fieldsets = [*before, (title, {**options, "fields": fields})]
    page.readonly_fields = [*page.readonly_fields, *lines]


class EntryAdminMixin(TrashDeleteMixin, StaleFormMixin, FormModeMixin):
    """Mixed into a module's `ModelAdmin` before it (`class X(EntryAdminMixin, Base)`)."""

    def _shows_nsfw(self, request: HttpRequest) -> bool:
        """With the PIN, and a kind that can have the mark: the box, column and filter."""
        return request_mode(request) is PrivacyMode.PRIVATE and can_be_nsfw(self.model.entry_kind())

    def get_list_display(self, request: HttpRequest) -> Any:
        extra = ["nsfw_mark"] if self._shows_nsfw(request) else []
        return [*super().get_list_display(request), *extra]

    def get_list_filter(self, request: HttpRequest) -> Any:
        extra = [NSFW_FIELD] if self._shows_nsfw(request) else []
        return [*super().get_list_filter(request), *extra]

    @admin.display(description="NSFW", ordering=NSFW_FIELD)
    def nsfw_mark(self, obj: Entry) -> str:
        return "✓" if obj.nsfw else ""

    def get_fieldsets(self, request: HttpRequest, obj: Any = None) -> Any:
        """The module's fields, then the NSFW box, only with the PIN: for a kind that can
        have the mark, or to take the mark off an entry that has it. A module never lists
        the box itself."""
        fieldsets = list(super().get_fieldsets(request, obj))
        marked = obj is not None and obj.nsfw and request_mode(request) is PrivacyMode.PRIVATE
        if self._shows_nsfw(request) or marked:
            title, options = fieldsets[-1]
            fieldsets[-1] = (title, {**options, "fields": (*options["fields"], NSFW_FIELD)})
        return fieldsets

    def render_change_form(
        self, request: HttpRequest, context: dict[str, Any], add: bool = False,
        change: bool = False, form_url: str = "", obj: Any = None,
    ) -> Any:  # fmt: skip
        """The button "Bản cũ" (`admin/change_form.html`): the backups to compare the entry with;
        and the boxes other modules add (`entry_boxes`)."""
        if obj is not None:
            context["old_versions_url"] = reverse("admin:sync_old_entry", args=[obj.pk])
            _add_entry_boxes(context["adminform"], obj, mode=request_mode(request))
        return super().render_change_form(request, context, add, change, form_url, obj)

    # Pattern: Template Method — the module writes its own fields, then the kit writes the extras.
    def save_model(self, request: HttpRequest, obj: Any, form: Any, change: bool) -> None:
        mode = request_mode(request)
        if change:
            saved = self.update_from_form(request, obj, form, mode=mode)
            self.save_entry_extras(request, saved, form)
            self.save_nsfw(request, saved, form)
        else:
            saved = self.create_from_form(request, obj, form, mode=mode)
            self.save_entry_extras(request, saved, form)
        obj.pk = obj.id = saved.pk

    def update_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Entry:
        raise NotImplementedError

    def create_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Entry:
        raise NotImplementedError

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        page = super().get_changelist_instance(request)
        if "tag_names" in page.list_display:
            rows: QuerySet[Entry] = page.result_list
            tags = selectors.tags_by_entry(rows, mode=request_mode(request))
            for row in rows:
                setattr(row, TAG_NAMES, ", ".join(tags.get(row.pk, [])))
        return page

    @admin.display(description="Tag")
    def tag_names(self, obj: Entry) -> str:
        return str(getattr(obj, TAG_NAMES, ""))

    @admin.display(description="★", empty_value="")
    def star(self, obj: Entry) -> str:
        return "★" if obj.favorite else ""

    @admin.display(description="tên")
    def primary_name(self, obj: Entry) -> str:
        return getattr(obj, PRIMARY_NAME, None) or "—"

    def record_name(self, obj: Entry) -> str:
        return self.primary_name(obj)

    def save_nsfw(self, request: HttpRequest, obj: Entry, form: Any) -> None:
        """After an edit: the mark changes only through the vault service."""
        if NSFW_FIELD in form.changed_data:
            _, notes = services.set_nsfw_with_notes(
                obj.pk,
                mode=request_mode(request),
                nsfw=form.cleaned_data[NSFW_FIELD],
                now=services.clock.now(),
            )
            for note in notes:
                messages.info(request, note)

    def save_entry_extras(self, request: HttpRequest, obj: Entry, form: Any) -> None:
        """Save the title, tags, favourite and rating through their entry services."""
        data, changed = form.cleaned_data, form.changed_data
        mode, now = request_mode(request), services.clock.now()
        if "name" in changed and data["name"] != getattr(obj, PRIMARY_NAME, None):
            services.rename_entry(obj.pk, mode=mode, now=now, text=data["name"])
        if "tags" in changed:
            services.set_entry_tags(obj.pk, data["tags"], mode=mode, now=now)
        if "favorite" in changed:
            services.set_favorite(obj.pk, mode=mode, now=now, favorite=data["favorite"])
        if "rating" in changed and data["rating"] != obj.rating:
            services.set_rating(obj.pk, mode=mode, now=now, rating=data["rating"])

    def format_delete_refusal(self, obj: Any, error: selectors.VaultError) -> str:
        return error.public_message

    # Deleting moves to the trash (vault), never a hard delete: the trash and its purge are
    # the only ways an entry leaves, so sync records them (Phase 5).
    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        # Nothing cascades: the entries only move to the trash (restore is possible there).
        objects = list(objs)
        protected: list[str] = []
        for obj in objects:
            try:
                delete_guards.check_delete(obj.kind, obj.pk)
            except selectors.VaultError as error:
                message = self.format_delete_refusal(obj, error)
                if isinstance(objs, QuerySet):  # chosen in the list: the page names none of them
                    message = format_html("{}: {}", self.record_name(obj), message)
                if message not in protected:
                    protected.append(message)
        lines = [f"{self.record_name(obj)} → Thùng rác" for obj in objects]
        return lines, {}, set(), protected

    def delete_view(
        self, request: HttpRequest, object_id: str, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        try:
            return super().delete_view(request, object_id, extra_context)
        except selectors.VaultError as error:
            messages.error(request, error.public_message)
            return HttpResponseRedirect(request.path)

    def response_action(
        self, request: HttpRequest, queryset: QuerySet[Any], *args: Any, **kwargs: Any
    ) -> HttpResponse | None:
        if request.POST.get("action") != "delete_selected":
            return super().response_action(request, queryset, *args, **kwargs)
        try:
            with transaction.atomic():
                return super().response_action(request, queryset, *args, **kwargs)
        except selectors.VaultError as error:
            messages.error(request, error.public_message)
            return HttpResponseRedirect(request.get_full_path())

    def delete_model(self, request: HttpRequest, obj: Entry) -> None:
        services.trash_entry(obj.pk, mode=request_mode(request), now=services.clock.now())

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> None:
        with transaction.atomic():
            for entry in queryset:
                services.trash_entry(entry.pk, mode=request_mode(request), now=services.clock.now())
