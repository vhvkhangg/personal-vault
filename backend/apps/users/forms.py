"""Forms for the privacy pages. Validation of the PIN itself lives in services."""

from __future__ import annotations

from typing import Any

from django import forms

# No browser autofill or suggestions: they could show a PIN or name to an onlooker.
SECRET_ATTRS = {"autocomplete": "off"}
PIN_ATTRS = {**SECRET_ATTRS, "inputmode": "numeric", "maxlength": "6"}


class UnlockForm(forms.Form):
    pin = forms.CharField(label="PIN", widget=forms.PasswordInput(attrs=PIN_ATTRS))


class SetPinForm(forms.Form):
    password = forms.CharField(
        label="Mật khẩu tài khoản", widget=forms.PasswordInput(attrs=SECRET_ATTRS)
    )
    new_pin = forms.CharField(label="PIN mới", widget=forms.PasswordInput(attrs=PIN_ATTRS))
    confirm_pin = forms.CharField(
        label="Nhập lại PIN mới", widget=forms.PasswordInput(attrs=PIN_ATTRS)
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        if cleaned.get("new_pin") != cleaned.get("confirm_pin"):
            raise forms.ValidationError("Hai lần nhập PIN không khớp.")
        return cleaned
