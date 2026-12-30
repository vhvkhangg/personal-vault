from typing import TYPE_CHECKING

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.http import HttpRequest, HttpResponseRedirect
from django.shortcuts import redirect

from apps.users.forms import PasswordChangeForm
from apps.users.models import User
from shared.admin_names import RecordNameMixin

# UserAdmin is generic only in the type stubs, not at runtime.
if TYPE_CHECKING:
    BaseUserAdmin = UserAdmin[User]
else:
    BaseUserAdmin = UserAdmin

admin.site.password_change_form = PasswordChangeForm  # counts wrong old passwords


@admin.register(User)
class AccountAdmin(RecordNameMixin, BaseUserAdmin):
    """The single account: it can be edited (name) but not added or deleted.

    The flags that let it sign in to admin are read-only: unticking one would lock the
    owner out, and no second account can be created to get back in.
    """

    readonly_fields = ("is_active", "is_staff", "is_superuser", "last_login", "date_joined")

    def record_name(self, obj: User) -> str:
        return obj.get_username()

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: User | None = None) -> bool:
        return False

    def user_change_password(
        self, request: HttpRequest, id: str, form_url: str = ""
    ) -> HttpResponseRedirect:
        """Django's form here sets a password without asking for the old one: go to the
        page that asks. The account page's own button leads here."""
        return redirect("admin:password_change")
