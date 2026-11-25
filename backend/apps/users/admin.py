from typing import TYPE_CHECKING

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.http import HttpRequest

from apps.users.models import User

# UserAdmin is generic only in the type stubs, not at runtime.
if TYPE_CHECKING:
    BaseUserAdmin = UserAdmin[User]
else:
    BaseUserAdmin = UserAdmin


@admin.register(User)
class AccountAdmin(BaseUserAdmin):
    """The single account: it can be edited (password, name) but not added or deleted.

    The flags that let it sign in to admin are read-only: unticking one would lock the
    owner out, and no second account can be created to get back in.
    """

    readonly_fields = ("is_active", "is_staff", "is_superuser", "last_login", "date_joined")

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: User | None = None) -> bool:
        return False
