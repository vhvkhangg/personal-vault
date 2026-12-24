"""The restore page (docs/modules/sync.md → Restore from the app (S8)), served instead of the app
by `config/wsgi_restore.py`. Without a login: the users are in the database that is missing or
replaced. So it shows machine names, times, sizes and fixed messages only, never a record, and
never reads the database through Django. A folder's path is never in a URL."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.http import HttpRequest, HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from apps.sync import services
from apps.sync.services import Job, JobState, LiveDatabase
from apps.vault import services as vault

_NO_OWN_BACKUP = (
    "Chưa thấy bản sao lưu nào của máy này trong thư mục đồng bộ. Đợi Google Drive tải xong rồi "
    "thử lại."
)
_CAN_START = (JobState.CHOOSING, JobState.FAILED)


@dataclass(frozen=True)
class _WayOut:
    """What the page says of the database it found: the button that opens the app without a
    restore, why the page is open and what that button does."""

    leave_label: str
    reason: str = ""
    explanation: str = ""


_WAYS_OUT = {
    LiveDatabase.NONE: _WayOut(
        "Bắt đầu mới",
        reason=(
            "Trang này mở vì trên máy này chưa có dữ liệu của Personal Vault. Muốn lấy lại dữ liệu "
            "cũ, hãy khôi phục bản mới nhất."
        ),
        explanation=(
            "“Bắt đầu mới” mở Personal Vault chưa có dữ liệu nào. Chọn nút này khi đây là máy thứ "
            "hai của bạn hoặc bạn muốn làm lại từ đầu. Các bản sao lưu vẫn còn nguyên."
        ),
    ),
    LiveDatabase.DAMAGED: _WayOut(
        "Cứ mở Personal Vault",
        reason=(
            "Trang này mở vì file dữ liệu của Personal Vault trên máy này bị hỏng. Nên khôi phục "
            "bản mới nhất; file hỏng được cất lại, không bị xóa."
        ),
        explanation=(
            "“Cứ mở Personal Vault” thử mở app bằng file hỏng: app có thể thiếu dữ liệu hoặc báo "
            "lỗi. Nếu không mở được, trang này sẽ hiện lại."
        ),
    ),
}
# A whole database, or one that another program holds.
_WAY_BACK = _WayOut("Quay lại Personal Vault")


@never_cache
@require_safe
def home(request: HttpRequest) -> HttpResponse:
    """The usual addresses of the app."""
    return HttpResponseRedirect(services.RESTORE_ADDRESS)


@never_cache
@require_safe
def app_address(request: HttpRequest) -> HttpResponse:
    """The address a waiting page asks for. It leads to this page, but is a 404 while this server
    ends: the waiting page must get its 200 from the server that opens next."""
    if services.current_restore.current().state is JobState.LEAVING:
        return HttpResponseNotFound()
    return HttpResponseRedirect(services.RESTORE_ADDRESS)


@never_cache
@require_safe
def show(request: HttpRequest) -> HttpResponse:
    job = services.current_restore.current()
    # Restored: the app opens by itself, for whoever looks at the page first.
    return _leave(request) if job.state is JobState.DONE else _page(request, job)


@never_cache
@require_POST
def look_folder(request: HttpRequest) -> HttpResponse:
    """The backups in a folder that the owner names; nothing is kept yet."""
    if services.current_restore.current().state not in _CAN_START:
        return _present_state()
    return _page(request, Job(JobState.CHOOSING, folder=request.POST.get("folder", "")))


@never_cache
@require_POST
def start(request: HttpRequest) -> HttpResponse:
    now = vault.clock.now()
    failed = request.POST.get("give_up")
    if failed is not None:
        services.current_restore.start_giving_up(failed, now=now)
    else:
        name, folder = request.POST.get("name", ""), request.POST.get("folder")
        services.current_restore.start(name, now=now, folder=folder)
    return _present_state()


@never_cache
@require_POST
def answer(request: HttpRequest) -> HttpResponse:
    job = request.POST.get("job", "")
    match request.POST.get("answer"):
        case "yes":
            services.current_restore.agree(job)
        case "no":
            services.current_restore.decline(job)
    return _present_state()


@never_cache
@require_POST
def leave(request: HttpRequest) -> HttpResponse:
    return _leave(request)


def _present_state() -> HttpResponse:
    """Whatever a form did or did not change, the page says what is so now."""
    return HttpResponseRedirect(services.RESTORE_ADDRESS)


def _leave(request: HttpRequest) -> HttpResponse:
    try:
        has_left = services.current_restore.leave()
    except services.SyncBusy as busy:
        return _page(request, services.current_restore.current(), notice=busy.public_message)
    return _waiting(request) if has_left else _present_state()


def _waiting(request: HttpRequest) -> HttpResponse:
    context = {"title": "Đang mở Personal Vault", "address": services.APP_ADDRESS}
    return render(request, "sync/waiting.html", context)


def _page(request: HttpRequest, job: Job, *, notice: str = "") -> HttpResponse:
    if job.state is JobState.LEAVING:
        return _waiting(request)
    context: dict[str, Any] = {
        "job": job,
        "notices": [text for text in (notice, job.message) if text],
    }
    if job.state in _CAN_START:
        context |= _to_choose(job)
    if job.choice is not None:
        context["notes"] = services.restore_notes(job.choice)
    return render(request, "sync/restore_page.html", context)


def _to_choose(job: Job) -> dict[str, Any]:
    """The backups to offer, or why there are none, and the way out."""
    backups: list[services.BackupFile] = []
    problem, can_name_folder = "", False
    try:
        backups = services.list_backups(folder=job.folder)
        problem = "" if backups else _NO_OWN_BACKUP
    except services.BackupError as error:
        problem = str(error)
        is_about_folder = isinstance(error, services.NoBackupsFound | services.SyncFolderUnreadable)
        can_name_folder = is_about_folder or job.folder is not None
    return {
        "backups": backups,
        "problem": "" if problem == job.message else problem,
        "can_name_folder": can_name_folder,
        "way_out": _WAYS_OUT.get(services.look_at_database(), _WAY_BACK),
    }
