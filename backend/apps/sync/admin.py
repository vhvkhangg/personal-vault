"""Sync status in admin (PRIVATE-mode tool), read-only: sync is turned on with
`manage.py sync_setup` (no passphrase: the app makes the key or takes it from the key
files), and the page says only whether this machine has a key, never the key. The
status is rendered on the page itself (never kept in the messages store, which could
outlive a lock), so it shows before set-up too, and nothing is kept on the shared admin
object between requests. The "Đồng bộ ngay" button (slice 3) shows its outcome through
that same status: the last bundle sent, what arrived, any problem.

The conflict queue (slice 4): both versions side by side, from the PRIVATE-mode
selector, and (slice 5) two POST views that resolve it, "Giữ bản máy này" and "Lấy bản máy
kia", with a confirmation page for a choice that deletes the record on both machines. Their
messages are fixed texts, never a record value."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from apps.sync import selectors, services
from apps.sync.models import Conflict, Machine, ProblemKind
from apps.vault import services as vault
from apps.vault.admin_filters import RecordTypeFilter
from apps.vault.selectors import record_label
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
        backup_now = self.admin_site.admin_view(require_POST(self.backup_now_view))
        ask_resend = self.admin_site.admin_view(require_POST(self.ask_resend_view))
        return [
            path("sync-now/", sync_now, name="sync_sync_now"),
            path("backup-now/", backup_now, name="sync_backup_now"),
            path("ask-resend/", ask_resend, name="sync_ask_resend"),
            *super().get_urls(),
        ]

    def ask_resend_view(self, request: HttpRequest) -> HttpResponse:
        mode = request_mode(request)
        if mode is not PrivacyMode.PRIVATE:
            raise PermissionDenied
        machine = request.POST.get("machine", "")
        try:
            sequence = int(request.POST.get("sequence", ""))
            if request.POST.get("confirmed") == "1":
                services.ask_resend(machine=machine, sequence=sequence, now=vault.clock.now())
            else:
                status = selectors.machine_status(mode=mode)
                if not any(
                    p.machine == machine and p.ask_sequence == sequence for p in status.problems
                ):
                    raise services.AskRefused(services.AskRefused.public_message)
                return TemplateResponse(
                    request,
                    "sync/ask_resend_confirm.html",
                    {
                        **self.admin_site.each_context(request),
                        "title": "Nhờ máy kia gửi lại",
                        "machine": machine,
                        "sequence": sequence,
                    },
                )
        except ValueError, services.AskRefused:
            messages.error(request, services.AskRefused.public_message)
        return HttpResponseRedirect(reverse("admin:sync_machine_changelist"))

    def backup_now_view(self, request: HttpRequest) -> HttpResponse:
        if request_mode(request) is not PrivacyMode.PRIVATE:
            raise PermissionDenied
        try:
            services.backup_now(now=vault.clock.now())
        except services.BackupError as error:
            return self.changelist_view(request, {"backup_feedback": str(error)})
        return HttpResponseRedirect(reverse("admin:sync_machine_changelist"))

    def sync_now_view(self, request: HttpRequest) -> HttpResponse:
        if request_mode(request) is not PrivacyMode.PRIVATE:
            raise PermissionDenied  # admin is PRIVATE-only already; never rely on one gate
        # A problem is kept for the status page; set-up gaps show there too.
        try:
            with suppress(services.SyncError):
                services.sync_now(now=vault.clock.now())
        except DatabaseError:
            return HttpResponse(
                selectors.PROBLEM_MESSAGES[ProblemKind.UNEXPECTED],
                status=503,
                content_type="text/plain; charset=utf-8",
            )
        return HttpResponseRedirect(reverse("admin:sync_machine_changelist"))

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class _Resolve(Protocol):
    def __call__(
        self, conflict_id: UUID, *, mode: PrivacyMode, seen: services.Seen, now: datetime
    ) -> None: ...


@dataclass(frozen=True)
class _Choice:
    """One of the two buttons: its label, its outcome message and when it deletes."""

    name: str
    label: str
    done: str
    resolve: _Resolve
    deletes: Callable[[selectors.ConflictDetail], bool]


_KEEP = _Choice(name="keep", label="Giữ bản máy này", done="Đã giữ bản máy này.",
                resolve=services.keep_here, deletes=lambda d: d.keep_deletes)  # fmt: skip
_TAKE = _Choice(name="take", label="Lấy bản máy kia", done="Đã lấy bản máy kia.",
                resolve=services.take_there, deletes=lambda d: d.take_deletes)  # fmt: skip


def _seen(request: HttpRequest) -> services.Seen:
    """The revs and new-here digest the page showed, from the form; ValueError on bad revs."""
    here = request.POST.get("here_rev", "")
    return services.Seen(
        here=UUID(here) if here else None,
        there=UUID(request.POST.get("there_rev", "")),
        new_here=request.POST.get("new_here", ""),
    )


@admin.register(Conflict)
class ConflictAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["record", "kind", "machine", "sequence", "detected_at", "closed_how"]
    list_filter = [RecordTypeFilter, "kind", ("closed_at", admin.EmptyFieldListFilter)]
    # The other machine's record is shown through the selector below, never as raw JSON.
    readonly_fields = ["record"]
    fields = ["record", "entity_id", "kind", "machine", "sequence", "detected_at",
              "closed_at", "closed_how"]  # fmt: skip
    change_form_template = "sync/conflict_change_form.html"

    @admin.display(description="loại bản ghi", ordering="entity")
    def record(self, conflict: Conflict) -> str:
        return record_label(conflict.entity)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Conflict]:
        return selectors.list_conflicts(mode=request_mode(request))

    def get_urls(self) -> list[URLPattern]:
        keep = self.admin_site.admin_view(require_POST(self.keep_view))
        take = self.admin_site.admin_view(require_POST(self.take_view))
        return [
            path("<uuid:conflict_id>/keep/", keep, name="sync_conflict_keep"),
            path("<uuid:conflict_id>/take/", take, name="sync_conflict_take"),
            *super().get_urls(),
        ]

    def keep_view(self, request: HttpRequest, conflict_id: UUID) -> HttpResponse:
        return self._resolve(request, conflict_id, _KEEP)

    def take_view(self, request: HttpRequest, conflict_id: UUID) -> HttpResponse:
        return self._resolve(request, conflict_id, _TAKE)

    @method_decorator(sensitive_variables())  # `detail` holds both versions
    def _resolve(self, request: HttpRequest, conflict_id: UUID, choice: _Choice) -> HttpResponse:
        mode = request_mode(request)
        if mode is not PrivacyMode.PRIVATE:
            raise PermissionDenied  # admin is PRIVATE-only already; never rely on one gate
        detail = selectors.conflict_detail(conflict_id, mode=mode)
        if detail is None:
            raise Http404
        change_page = reverse("admin:sync_conflict_change", args=[conflict_id])
        try:
            seen = _seen(request)
        except ValueError:
            messages.error(request, services.ConflictStale.public_message)
            return HttpResponseRedirect(change_page)
        if choice.deletes(detail) and request.POST.get("confirmed") != "1":
            context = {**self.admin_site.each_context(request), "title": choice.label,
                       "detail": detail, "choice": choice, "seen": seen}  # fmt: skip
            return TemplateResponse(request, "sync/conflict_confirm.html", context)
        try:
            choice.resolve(conflict_id, mode=mode, seen=seen, now=vault.clock.now())
        except services.ResolveError as refused:
            messages.error(request, refused.public_message)
            return HttpResponseRedirect(change_page)
        messages.success(request, choice.done)
        return HttpResponseRedirect(reverse("admin:sync_conflict_changelist"))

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
        choices = [(choice, choice.deletes(detail)) for choice in (_KEEP, _TAKE)]
        context = {**(extra_context or {}), "conflict_detail": detail, "conflict_choices": choices}
        return super().change_view(request, object_id, form_url, context)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
