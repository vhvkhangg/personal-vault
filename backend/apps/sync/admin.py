"""Sync status in admin (PRIVATE-mode tool), read-only: set up with `sync_setup`. The
status is shown as a message on the page, so it shows before set-up too, and nothing is
kept on the shared admin object between requests."""

from __future__ import annotations

from typing import Any

from django.contrib import admin, messages
from django.http import HttpRequest, HttpResponse

from apps.sync import selectors
from apps.sync.models import Machine
from shared.privacy import request_mode


@admin.register(Machine)
class MachineAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["name"]

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        status = selectors.machine_status(mode=request_mode(request))
        self.message_user(
            request,
            f"Máy này: {status.name or 'chưa đặt tên (chạy sync_setup)'} · passphrase: "
            f"{'đã đặt' if status.passphrase_set else 'chưa đặt'} · "
            f"thay đổi chờ gửi: {status.waiting}",
            level=messages.INFO,
        )
        return super().changelist_view(request, extra_context)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
