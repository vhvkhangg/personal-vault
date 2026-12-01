"""Sync status in admin (PRIVATE-mode tool), read-only: set up with `sync_setup`. The
status is rendered on the page itself (never kept in the messages store, which could
outlive a lock), so it shows before set-up too, and nothing is kept on the shared admin
object between requests. The "Đồng bộ ngay" button (slice 3) shows its outcome through
that same status: the last bundle sent, what arrived, any problem.

The conflict queue (slice 4) is read-only here: both versions side by side, from the
PRIVATE-mode selector; resolving it is slice 5."""

from __future__ import annotations

from contextlib import suppress
from typing import Any
from uuid import UUID

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import URLPattern, path, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from apps.sync import selectors, services
from apps.sync.models import Conflict, Machine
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


@admin.register(Conflict)
class ConflictAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["entity", "kind", "machine", "sequence", "detected_at", "closed_how"]
    list_filter = ["kind", ("closed_at", admin.EmptyFieldListFilter)]
    # The other machine's record is shown through the selector below, never as raw JSON.
    fields = ["entity", "entity_id", "kind", "machine", "sequence", "detected_at",
              "closed_at", "closed_how"]  # fmt: skip
    change_form_template = "sync/conflict_change_form.html"

    def get_queryset(self, request: HttpRequest) -> QuerySet[Conflict]:
        return selectors.list_conflicts(mode=request_mode(request))

    @method_decorator(sensitive_variables())
    def change_view(
        self,
        request: HttpRequest,
        object_id: str,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        try:
            conflict_id = UUID(object_id)
        except ValueError:
            raise Http404 from None
        detail = selectors.conflict_detail(conflict_id, mode=request_mode(request))
        if detail is None:
            raise Http404
        context = {**(extra_context or {}), "conflict_detail": detail}
        return super().change_view(request, object_id, form_url, context)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
