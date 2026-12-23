"""Forms for the privacy pages and the password change. Validation of the PIN itself and the
attempt limits live in services."""

from __future__ import annotations

from typing import Any

from django import forms
from django.contrib.admin.forms import AdminPasswordChangeForm
from django.views.decorators.debug import sensitive_variables

from apps.users import services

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


class PasswordChangeForm(AdminPasswordChangeForm):
    """Django admin's form, with wrong old passwords counted like wrong logins."""

    @sensitive_variables("old_password")
    def clean_old_password(self) -> str:
        old_password: str = self.cleaned_data["old_password"]
        try:
            services.check_account_password(self.user, old_password, now=services.clock.now())
        except services.WrongPassword:  # wrong, or login is locked: the same answer
            raise forms.ValidationError(
                self.error_messages["password_incorrect"], code="password_incorrect"
            ) from None
        return old_password
