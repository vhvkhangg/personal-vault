"""Forms for the privacy pages. Validation of the PIN itself lives in services."""

from __future__ import annotations

from typing import Any

from django import forms

# Browsers ignore autocomplete="off" on password fields and offer to save them; then
# anyone in PUBLIC mode would get the PIN suggested. "one-time-code" is never saved.
PIN_ATTRS = {"autocomplete": "one-time-code", "inputmode": "numeric", "maxlength": "6"}
# "new-password" stops the browser from filling in the saved account password here.
PASSWORD_ATTRS = {"autocomplete": "new-password"}


class UnlockForm(forms.Form):
    pin = forms.CharField(label="PIN", widget=forms.PasswordInput(attrs=PIN_ATTRS))


class SetPinForm(forms.Form):
    password = forms.CharField(
        label="Mật khẩu tài khoản",
        strip=False,  # like Django's login form: spaces can be part of a password
        widget=forms.PasswordInput(attrs=PASSWORD_ATTRS),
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
