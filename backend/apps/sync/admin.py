"""Sync status in admin (PRIVATE-mode tool), read-only: set up with `sync_setup`. The
status is rendered on the page itself (never kept in the messages store, which could
outlive a lock), so it shows before set-up too, and nothing is kept on the shared admin
object between requests."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.http import HttpRequest, HttpResponse

from apps.sync import selectors
from apps.sync.models import Machine
from shared.privacy import request_mode


@admin.register(Machine)
class MachineAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["name"]
    change_list_template = "sync/machine_change_list.html"

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        status = selectors.machine_status(mode=request_mode(request))
        return super().changelist_view(request, {**(extra_context or {}), "sync_status": status})

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
