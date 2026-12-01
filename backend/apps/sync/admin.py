"""Sync status in admin (PRIVATE-mode tool), read-only: set up with `sync_setup`. The
status is rendered on the page itself (never kept in the messages store, which could
outlive a lock), so it shows before set-up too, and nothing is kept on the shared admin
object between requests. The "Đồng bộ ngay" button (slice 3) shows its outcome through
that same status: the last bundle sent, what arrived, any problem."""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import URLPattern, path, reverse
from django.views.decorators.http import require_POST

from apps.sync import selectors, services
from apps.sync.models import Machine
from apps.vault import services as vault
from shared.privacy import PrivacyMode, request_mode


@admin.register(Machine)
class MachineAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["name"]
    change_list_template = "sync/machine_change_list.html"

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        status = selectors.machine_status(mode=request_mode(request))
        return super().changelist_view(request, {**(extra_context or {}), "sync_status": status})

    def get_urls(self) -> list[URLPattern]:
        sync_now = self.admin_site.admin_view(require_POST(self.sync_now_view))
        return [path("sync-now/", sync_now, name="sync_sync_now"), *super().get_urls()]

    def sync_now_view(self, request: HttpRequest) -> HttpResponse:
        if request_mode(request) is not PrivacyMode.PRIVATE:
            raise PermissionDenied  # admin is PRIVATE-only already; never rely on one gate
        # A problem is kept for the status page; set-up gaps show there too.
        with suppress(services.SyncError):
            services.sync_now(now=vault.clock.now())
        return HttpResponseRedirect(reverse("admin:sync_machine_changelist"))

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
