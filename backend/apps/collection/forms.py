"""The admin forms of a collection: filled by hand, by conditions, and a new one, where the
owner chooses (docs/modules/small-gaps.md → 3. Collections)."""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.db.models import TextChoices

from apps.collection import services
from apps.collection.models import Collection
from apps.collection.rules import (
    InvalidRule,
    InvalidRuleRating,
    NoCondition,
    Rule,
    RuleOrder,
    TagWantedAndUnwanted,
    readable,
    rule_kinds,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import TaggedEntryForm, entry_tag_choices
from apps.vault.models import NAME_MAX_LENGTH

FORM_FIELDS = ("name", "description", "tags", "favorite")
FILLING_FIELD = "filling"
FILLING_LABEL = "Cách xếp mục"
CHOOSE_FILLED = "Chọn “Tự đầy theo điều kiện” để dùng các điều kiện này."
CONDITION_FIELDS = {key: f"rule_{key}" for key in Rule().to_json()}  # key of the rule → its box
_REFUSED = {
    "invalid_choice": InvalidRule.public_message,
    "invalid_list": InvalidRule.public_message,
}


class Filling(TextChoices):
    BY_HAND = "by_hand", "Tự chọn từng mục"
    BY_CONDITIONS = "by_conditions", "Tự đầy theo điều kiện"


class CollectionForm(TaggedEntryForm):
    """What every collection has; the whole form of one filled by hand."""

    new_rule: dict[str, object] | None = None  # to write, once the form is valid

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

    def clean_nsfw(self) -> bool:
        nsfw: bool = self.cleaned_data["nsfw"]
        # `instance` still has the saved mark: Django copies the form's values later.
        if not self.instance._state.adding and nsfw != self.instance.nsfw:
            try:
                services.check_new_mark(self.instance.pk)
            except services.CollectionNotEmpty as error:
                raise forms.ValidationError(error.public_message) from error
        return nsfw


class _OrderField(forms.ChoiceField):
    """Not sent (its box is disabled by the script) means not changed."""

    def has_changed(self, initial: Any, data: Any) -> bool:
        return bool(data) and super().has_changed(initial, data)


class _ConditionsForm(CollectionForm):
    rule_kinds = forms.MultipleChoiceField(
        label="Loại",
        required=False,
        choices=lambda: [(kind, vault_reads.kind_label(kind)) for kind in rule_kinds()],
        widget=forms.CheckboxSelectMultiple,
        error_messages=_REFUSED,
    )
    rule_tags = forms.MultipleChoiceField(
        label="Có đủ các tag",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        error_messages=_REFUSED,
    )
    rule_without_tags = forms.MultipleChoiceField(
        label="Không có các tag",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        error_messages=_REFUSED,
    )
    rule_rating_from = forms.IntegerField(
        label="Điểm từ",
        required=False,
        # No number box: a browser sends "8-10" from one as nothing, which asks for no rating.
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "off"}),
        error_messages={"invalid": InvalidRuleRating.public_message},
    )
    rule_favorite = forms.BooleanField(label="Yêu thích", required=False)
    rule_statuses = forms.MultipleChoiceField(
        label="Trạng thái",
        required=False,
        choices=lambda: list(vault_reads.entry_status_choices().items()),
        widget=forms.CheckboxSelectMultiple,
        error_messages=_REFUSED,
    )
    rule_order = _OrderField(
        label="Xếp theo", required=False, choices=RuleOrder.choices, error_messages=_REFUSED
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        stored = (readable(self.instance.rule) or Rule()).to_json()
        tags = entry_tag_choices(mode=self.mode)
        offered = {str(tag_id) for _group, in_group in tags for tag_id, _name in in_group}
        for key in ("tags", "without_tags"):
            cast("forms.MultipleChoiceField", self.fields[CONDITION_FIELDS[key]]).choices = tags
            # One this mode does not see is no box: it must not count as unticked.
            stored[key] = [tag for tag in cast("list[str]", stored[key]) if tag in offered]
        self.initial.update({name: stored[key] for key, name in CONDITION_FIELDS.items()})

    def clean_rule_order(self) -> str:
        return str(self.cleaned_data["rule_order"] or self.initial["rule_order"])

    def _conditions_changed(self) -> bool:
        return not set(CONDITION_FIELDS.values()).isdisjoint(self.changed_data)

    def _clean_conditions(self) -> None:
        """The rule of the boxes, checked by the service: first each alone, for its refusal to
        stand beside it."""
        typed = {
            key: self.cleaned_data[name]
            for key, name in CONDITION_FIELDS.items()
            if name in self.cleaned_data
        }
        for key, value in typed.items():
            try:
                services.clean_rule({key: value}, mode=self.mode)
            except NoCondition:
                continue  # only all of them together must ask something
            except vault_reads.VaultError as error:
                self.add_error(CONDITION_FIELDS[key], error.public_message)
        if not self.errors.keys().isdisjoint(CONDITION_FIELDS.values()):
            return
        try:
            services.clean_rule(typed, mode=self.mode)
        except TagWantedAndUnwanted as error:
            self.add_error("rule_without_tags", error.public_message)
        except NoCondition as error:
            self.add_error("rule_kinds", error.public_message)
        else:
            self.new_rule = typed


class FilledCollectionForm(_ConditionsForm):
    """The edit page of one that fills itself: its rule is written only when a box changed, so
    a tag this mode does not see, or a rule it cannot read, stays as it was."""

    def clean(self) -> dict[str, Any]:
        data = super().clean() or self.cleaned_data
        if self._conditions_changed():
            self._clean_conditions()
        return data


class NewCollectionForm(_ConditionsForm):
    filling = forms.ChoiceField(
        label=FILLING_LABEL,
        required=False,  # not sent: by hand, as its first choice
        choices=Filling.choices,
        initial=Filling.BY_HAND,
        widget=forms.RadioSelect,
        help_text="Tạo xong không đổi được. Tự đầy: app tự đưa vào mọi mục hợp điều kiện.",
    )

    class Media:
        js = ("collection/filling.js",)

    def clean(self) -> dict[str, Any]:
        data = super().clean() or self.cleaned_data
        if data.get(FILLING_FIELD) == Filling.BY_CONDITIONS:
            self._clean_conditions()
        elif self._conditions_changed():
            self.add_error(FILLING_FIELD, CHOOSE_FILLED)
        return data
