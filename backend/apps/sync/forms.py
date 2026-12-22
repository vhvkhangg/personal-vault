"""The forms of the sync page (docs/modules/sync.md → Turning on from the page (S5b)). They
only show and keep what the owner typed: the services check every value."""

from __future__ import annotations

from typing import Any, cast

from django import forms
from django.utils.html import format_html

from apps.sync import services


class RenameForm(forms.Form):
    name = forms.CharField(
        label="Tên máy này",
        help_text="Để máy kia nhận ra máy này. Ví dụ: laptop-7f3a9c.",
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )


class ChooseFolderForm(forms.Form):
    """The folders offered, the first one ticked, each with what will happen there."""

    folder = forms.ChoiceField(label="Thư mục", widget=forms.RadioSelect)

    def __init__(self, *args: Any, choices: services.FolderChoices, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        field = cast("forms.ChoiceField", self.fields["folder"])
        field.choices = [
            (
                str(choice.path),
                format_html('{}<br><span class="help">{}</span>', str(choice.path), choice.text),
            )
            for choice in choices.folders
        ]
        if choices.folders:
            self.initial["folder"] = str(choices.folders[0].path)


class TurnOnForm(ChooseFolderForm, RenameForm):
    field_order = ("folder", "name")


class LookFolderForm(forms.Form):
    path = forms.CharField(
        label="Đường dẫn thư mục",
        help_text="Dán đường dẫn, ví dụ E:\\Dong bo\\PersonalVault.",
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "off", "size": 60}),
    )
