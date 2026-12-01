"""Sync status in admin (PRIVATE-mode tool), read-only: set up with `sync_setup`."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from apps.sync import selectors
from apps.sync.models import Machine
from shared.privacy import request_mode


@admin.register(Machine)
class MachineAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["name", "passphrase", "waiting"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Machine]:
        self._status = selectors.machine_status(mode=request_mode(request))
        return Machine.objects.all()

    @admin.display(description="passphrase")
    def passphrase(self, obj: Machine) -> str:
        return "đã đặt" if self._status.passphrase_set else "chưa đặt"

    @admin.display(description="thay đổi chờ gửi")
    def waiting(self, obj: Machine) -> int:
        return self._status.waiting

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
