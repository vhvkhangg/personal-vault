"""Sync in admin, with and without the PIN. The "Máy này" page turns sync on, renames the
machine and changes its folder (docs/modules/sync.md → Turning on from the page (S5b)):
thin POST views over the services, whose refusals render the same page again with what was
typed. It says only where the key is, never the key; a path is never in a URL. The status is
rendered on the page itself, so it shows before set-up too, and nothing is kept on the shared
admin object between requests. The messages store could outlive a lock, so it gets fixed
sentences only, which count and name no record. Among them are the answers of "Đồng bộ ngay"
and "Sao lưu ngay" (S8c); what was sent, what arrived and any problem stand on the page.

The conflict queue (slice 4): both versions side by side, from the selector that hides a
conflict touching an NSFW entry without the PIN, and (slice 5) three POST views that resolve
it: "Giữ bản máy này" and "Lấy bản máy kia", with a confirmation page for a choice that
deletes the record on both machines, and "Lưu lựa chọn", a side for each field. Their messages
are fixed texts, never a record value, and an address names fields only."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.contrib import admin, messages
from django.db import DatabaseError
from django.db.models import QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST

from apps.sync import admin_old_versions as old_pages
from apps.sync import selectors, services
from apps.sync.forms import ChooseFolderForm, LookFolderForm, RenameForm, TurnOnForm
from apps.sync.models import Conflict, Machine, ProblemKind
from apps.vault import services as vault
from apps.vault.admin_filters import RecordTypeFilter
from apps.vault.admin_kit import check_page_mode
from apps.vault.selectors import record_label
from shared.admin_names import RecordNameMixin
from shared.privacy import PrivacyMode, request_mode

_REFUSED = (services.SetupError, services.SyncError)
_get_or_post = require_http_methods(["GET", "HEAD", "POST"])


def _turn_on_context(
    status: selectors.MachineStatus,
    *,
    folder: Path | None = None,
    path: str = "",
    name: str | None = None,
) -> dict[str, Any]:
    """What turning on shows: the folders found, `folder` first, and a name (as typed, else
    the proposed one)."""
    choices = services.folder_choices(extra=folder)
    shown_name = choices.proposed_name if name is None else name
    return {
        "turn_on_form": TurnOnForm(choices=choices, initial={"name": shown_name}),
        "path_form": LookFolderForm(initial={"path": path}),
        "folder_fixed": status.folder_fixed,
    }


def _sync_answer(
    result: services.SyncResult, status: selectors.MachineStatus, *, has_to_send: bool
) -> tuple[int, str]:
    """The level and text of what "Đồng bộ ngay" answers after a sync: fixed sentences that
    count no record, so the same with and without the PIN."""
    is_sent = result.sent is not None
    match is_sent, result.received > 0 or result.applied > 0:
        case True, True:
            texts = ["Đồng bộ xong: đã gửi và nhận phần mới."]
        case True, False:
            texts = ["Đồng bộ xong: đã gửi phần mới."]
        case False, True:
            texts = ["Đồng bộ xong: đã nhận phần mới."]
        case _:
            texts = ["Đồng bộ xong: không có gì mới."]
    if is_sent:
        texts.append("Đợi Google Drive tải lên xong rồi hãy tắt máy.")
    if has_to_send:
        texts.append("Vẫn còn thay đổi chưa gửi.")
    has_problem = bool(status.problems or status.backup_problem)
    if has_problem:
        texts.append("Còn việc cần xem, ghi ở bên dưới.")
    level = messages.WARNING if has_to_send or has_problem else messages.SUCCESS
    return level, " ".join(texts)


@admin.register(Machine)
class MachineAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["name"]
    change_list_template = "sync/machine_change_list.html"

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        status = selectors.machine_status(mode=request_mode(request))
        context: dict[str, Any] = {
            "sync_status": status,
            "has_to_send": services.has_to_send(),
            **(extra_context or {}),
        }
        if status.name is None and "turn_on_form" not in context:
            context |= _turn_on_context(status)
        if services.can_rename():
            context.setdefault("rename_form", RenameForm(initial={"name": status.name}))
        else:
            context.pop("rename_form", None)  # refused in a page left open since
        return super().changelist_view(request, context)

    def turn_on_view(self, request: HttpRequest) -> HttpResponse:
        typed, name = request.POST.get("folder", ""), request.POST.get("name", "")
        folder: Path | None = None
        try:
            folder = services.accepted_folder(typed)
            machine = services.turn_on(folder=folder, name=name, now=vault.clock.now())
        except services.AlreadyTurnedOn as refused:  # the page has the button it names
            return self.changelist_view(request, {"setup_error": refused.public_message})
        except _REFUSED as refused:
            return self._choice_page(request, refused, folder=folder, typed=typed, name=name)
        first_sync = (
            "Lần đồng bộ đầu tự chạy trong 15 phút tới; muốn chạy ngay thì bấm “Đồng bộ ngay”."
            if settings.SYNC_AUTOMATIC
            else "Bấm “Đồng bộ ngay” để đồng bộ lần đầu."
        )
        messages.success(request, f"Đã bật đồng bộ cho máy “{machine.name}”. {first_sync}")
        return HttpResponseRedirect(reverse("admin:sync_machine_changelist"))

    def look_folder_view(self, request: HttpRequest) -> HttpResponse:
        """Show one more folder, first and chosen, on the page the form came from, with the
        machine name typed there."""
        typed, name = request.POST.get("path", ""), request.POST.get("name")
        try:
            folder = services.accepted_folder(typed)
        except services.SetupError as refused:
            return self._choice_page(request, refused, typed=typed, name=name)
        return self._choice_page(request, folder=folder, name=name)

    def folder_view(self, request: HttpRequest) -> HttpResponse:
        """Choose another folder for a machine already set up."""
        changelist = HttpResponseRedirect(reverse("admin:sync_machine_changelist"))
        if request.method != "POST":
            status = selectors.machine_status(mode=request_mode(request))
            return changelist if status.name is None else self._choice_page(request)
        typed = request.POST.get("folder", "")
        folder: Path | None = None
        try:
            folder = services.accepted_folder(typed)
            services.change_folder(folder=folder, now=vault.clock.now())
        except _REFUSED as refused:
            return self._choice_page(request, refused, folder=folder, typed=typed)
        messages.success(request, "Đã đổi thư mục đồng bộ.")
        return changelist

    def rename_view(self, request: HttpRequest) -> HttpResponse:
        typed = request.POST.get("name", "")
        try:
            machine = services.rename_machine(typed)
        except _REFUSED as refused:
            context = {
                "setup_error": refused.public_message,
                "rename_form": RenameForm(initial={"name": typed}),
            }
            return self.changelist_view(request, context)
        messages.success(request, f"Đã đổi tên máy thành “{machine.name}”.")
        return HttpResponseRedirect(reverse("admin:sync_machine_changelist"))

    def _choice_page(
        self,
        request: HttpRequest,
        refused: services.SetupError | services.SyncError | None = None,
        *,
        folder: Path | None = None,
        typed: str = "",
        name: str | None = None,
    ) -> HttpResponse:
        """The page that offers folders, `folder` first; a refused path stays in its field."""
        status = selectors.machine_status(mode=request_mode(request))
        path = typed if folder is None else ""
        error = "" if refused is None else refused.public_message
        if status.name is None:
            context = _turn_on_context(status, folder=folder, path=path, name=name)
            return self.changelist_view(request, {**context, "setup_error": error})
        chosen = status.folder_state is not selectors.FolderState.NONE
        return TemplateResponse(
            request,
            "sync/folder.html",
            {
                **self.admin_site.each_context(request),
                "title": "Đổi thư mục đồng bộ" if chosen else "Chọn thư mục đồng bộ",
                "setup_error": error,
                "folder_form": ChooseFolderForm(choices=services.folder_choices(extra=folder)),
                "path_form": LookFolderForm(initial={"path": path}),
                "folder_fixed": status.folder_fixed,
            },
        )

    def get_urls(self) -> list[URLPattern]:
        turn_on = self.admin_site.admin_view(require_POST(self.turn_on_view))
        look_folder = self.admin_site.admin_view(require_POST(self.look_folder_view))
        rename = self.admin_site.admin_view(require_POST(self.rename_view))
        folder = self.admin_site.admin_view(_get_or_post(self.folder_view))
        sync_now = self.admin_site.admin_view(require_POST(self.sync_now_view))
        backup_now = self.admin_site.admin_view(require_POST(self.backup_now_view))
        ask_resend = self.admin_site.admin_view(require_POST(self.ask_resend_view))
        restore = self.admin_site.admin_view(_get_or_post(self.restore_view))
        old = self.admin_site.admin_view(old_pages.backups_view)
        old_entry = self.admin_site.admin_view(old_pages.entry_backups_view)
        old_backup = self.admin_site.admin_view(old_pages.differences_view)
        old_record = self.admin_site.admin_view(old_pages.record_view)
        return [
            path("sync-now/", sync_now, name="sync_sync_now"),
            path("backup-now/", backup_now, name="sync_backup_now"),
            path("ask-resend/", ask_resend, name="sync_ask_resend"),
            path("turn-on/", turn_on, name="sync_turn_on"),
            path("look-folder/", look_folder, name="sync_look_folder"),
            path("rename/", rename, name="sync_rename"),
            path("folder/", folder, name="sync_folder"),
            path("restore/", restore, name="sync_restore"),
            path("old/", old, name="sync_old"),
            path("old/entry/<uuid:entry_id>/", old_entry, name="sync_old_entry"),
            path("old/<stamp>/", old_backup, name="sync_old_backup"),
            path("old/<stamp>/<entity>/<uuid:entity_id>/", old_record, name="sync_old_record"),
            *super().get_urls(),
        ]

    def ask_resend_view(self, request: HttpRequest) -> HttpResponse:
        machine = request.POST.get("machine", "")
        try:
            sequence = int(request.POST.get("sequence", ""))
            if request.POST.get("confirmed") == "1":
                services.ask_resend(machine=machine, sequence=sequence, now=vault.clock.now())
            else:
                status = selectors.machine_status(mode=request_mode(request))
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
        try:
            services.backup_now(now=vault.clock.now())
        except services.BackupError as error:
            return self.changelist_view(request, {"backup_feedback": str(error)})
        messages.success(request, "Đã sao lưu xong. Đợi Google Drive tải lên xong rồi hãy tắt máy.")
        return HttpResponseRedirect(reverse("admin:sync_machine_changelist"))

    def restore_view(self, request: HttpRequest) -> HttpResponse:
        """Ask, then end the app: the restore page opens in its place (`sync/views.py`)."""
        error = ""
        if request.method == "POST":
            try:
                services.leave_for(services.ExitCode.OPEN_RESTORE)
            except services.SyncBusy as busy:
                error = busy.public_message
            else:
                waiting = {"title": "Đang mở trang khôi phục", "address": services.RESTORE_ADDRESS}
                return TemplateResponse(request, "sync/waiting.html", waiting)
        context = {
            **self.admin_site.each_context(request),
            "title": "Khôi phục từ bản sao lưu",
            "setup_error": error,
        }
        return TemplateResponse(request, "sync/restore_confirm.html", context)

    def sync_now_view(self, request: HttpRequest) -> HttpResponse:
        now = vault.clock.now()
        result, failure, try_backup = None, "", True
        try:
            result = services.sync_now(now=now)
        except services.SyncBusy as error:
            failure, try_backup = error.public_message, False
        except services.SyncError as error:
            failure = error.public_message
        except DatabaseError:
            return HttpResponse(
                selectors.PROBLEM_MESSAGES[ProblemKind.UNEXPECTED],
                status=503,
                content_type="text/plain; charset=utf-8",
            )
        if try_backup:
            with suppress(services.BackupError, DatabaseError):
                services.backup_if_due(now=now)
        status = selectors.machine_status(mode=request_mode(request))
        if result is not None:
            messages.add_message(
                request, *_sync_answer(result, status, has_to_send=services.has_to_send())
            )
        elif status.name is not None:  # before set-up the page itself says all
            messages.error(request, failure)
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
    """What the page showed, from the form; ValueError on bad revs."""
    here = request.POST.get("here_rev", "")
    return services.Seen(
        here=UUID(here) if here else None,
        there=UUID(request.POST.get("there_rev", "")),
        new_here=request.POST.get("new_here", ""),
        nsfw=request.POST.get("here_nsfw") == "1",
    )


_PICK = "pick-"
_PICKED = "picked"  # in the address after a refusal: the page shows the owner's choices again


def _picks(request: HttpRequest) -> dict[str, services.Side]:
    """The side of each choice, from the form; ValueError on an unknown side."""
    return {
        name.removeprefix(_PICK): services.Side(request.POST[name])
        for name in request.POST
        if name.startswith(_PICK)
    }


def _said(picks: Mapping[str, services.Side]) -> str:
    """One machine for every field is that machine's button, and says the same."""
    sides = set(picks.values())
    if services.Side.THERE not in sides:
        return _KEEP.done
    return "Đã lưu lựa chọn." if services.Side.HERE in sides else _TAKE.done


def _chosen_there(request: HttpRequest, detail: selectors.ConflictDetail) -> Collection[str]:
    """The choices that stand on the other machine's side: the owner's after a refusal (the
    address names them, and a name the page does not have picks nothing), else the first ones."""
    if _PICKED in request.GET:
        return request.GET.getlist("there")
    return detail.preselected_there


@admin.register(Conflict)
class ConflictAdmin(RecordNameMixin, admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ["record", "kind", "machine", "sequence", "detected_at", "closed_how"]
    list_filter = [RecordTypeFilter, "kind", ("closed_at", admin.EmptyFieldListFilter)]
    # The other machine's record is shown through the selector below, never as raw JSON.
    readonly_fields = ["record"]
    fields = ["record", "entity_id", "kind", "machine", "sequence", "detected_at",
              "closed_at", "closed_how"]  # fmt: skip
    change_list_template = "sync/conflict_change_list.html"
    change_form_template = "sync/conflict_change_form.html"

    @admin.display(description="loại bản ghi", ordering="entity")
    def record(self, conflict: Conflict) -> str:
        return record_label(conflict.entity)

    def record_name(self, obj: Conflict) -> str:
        return self.record(obj)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Conflict]:
        return selectors.list_conflicts(mode=request_mode(request))

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        hidden = selectors.has_hidden_conflict(mode=request_mode(request))
        return super().changelist_view(
            request, {"hidden_conflict": hidden, **(extra_context or {})}
        )

    def get_urls(self) -> list[URLPattern]:
        keep = self.admin_site.admin_view(require_POST(self.keep_view))
        take = self.admin_site.admin_view(require_POST(self.take_view))
        fields = self.admin_site.admin_view(require_POST(self.fields_view))
        return [
            path("<uuid:conflict_id>/fields/", fields, name="sync_conflict_fields"),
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

    def fields_view(self, request: HttpRequest, conflict_id: UUID) -> HttpResponse:
        change_page = reverse("admin:sync_conflict_change", args=[conflict_id])
        closed = check_page_mode(request, back_to=change_page)
        if closed is not None:  # before the look-up: a hidden id answers like an unknown one
            return closed
        mode = request_mode(request)
        if selectors.get_conflict(conflict_id, mode=mode) is None:
            raise Http404
        try:
            seen, picks = _seen(request), _picks(request)
        except ValueError:
            messages.error(request, services.ConflictStale.public_message)
            return HttpResponseRedirect(change_page)
        try:
            notes = services.resolve_by_field(
                conflict_id, mode=mode, seen=seen, picks=picks, now=vault.clock.now()
            )
        except services.ConflictStale as stale:  # the choices start again
            messages.error(request, stale.public_message)
            return HttpResponseRedirect(change_page)
        except services.ResolveError as refused:
            messages.error(request, refused.public_message)
            there = sorted(choice for choice, side in picks.items() if side is services.Side.THERE)
            kept = urlencode({_PICKED: "1", "there": there}, doseq=True)
            return HttpResponseRedirect(f"{change_page}?{kept}")
        messages.success(request, " ".join([_said(picks), *notes]))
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
        context = {**(extra_context or {}), "conflict_detail": detail, "conflict_choices": choices,
                   "chosen_there": _chosen_there(request, detail),
                   "picked_before": _PICKED in request.GET}  # fmt: skip
        return super().change_view(request, object_id, form_url, context)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False
