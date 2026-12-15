"""Admin upload, preview and confirmation for file imports."""

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import PurePath
from uuid import UUID

from django.contrib import admin
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import render
from django.urls import reverse

from apps.portability.importers import IMPORTERS, Importer, UnknownModule
from apps.portability.parse import MAX_BYTES, TOO_LARGE, FileError, FileKind
from apps.portability.selectors import Preview, preview_import
from apps.portability.services import (
    ImportHasErrors,
    NothingChosen,
    PreviewChanged,
    RowWriteFailed,
    run_import,
)
from apps.vault.selectors import EntryNotFound, get_trashed_entry
from apps.vault.services import clock
from shared.privacy import request_mode

SESSION_KEY = "portability_import"
WAIT = timedelta(minutes=30)
GONE = "Hết thời gian chờ (30 phút) hoặc file đã được nhập. Tải file lên lại."
FILE_TYPE = "Chỉ nhận file .csv hoặc .json."


def _importer(module: str) -> Importer:
    try:
        return IMPORTERS.get(module)
    except UnknownModule:
        raise Http404 from None


def _page(
    request: HttpRequest,
    importer: Importer,
    *,
    preview: Preview | None = None,
    message: str = "",
    success: bool = False,
) -> HttpResponse:
    headings = ("Tên", "Định dạng", "Trạng thái")
    example = {
        column.heading: column.example for column in importer.columns if column.heading in headings
    }
    app, model = importer.kind.split(".")
    return render(
        request,
        "portability/import.html",
        {
            **admin.site.each_context(request),
            "title": "Nhập từ file",
            "importer": importer,
            "preview": preview,
            "message": message,
            "success": success,
            "example": json.dumps([example], ensure_ascii=False, indent=2),
            "change_url": f"admin:{app}_{model}_change",
            "list_url": reverse(f"admin:{app}_{model}_changelist"),
        },
    )


def _upload(request: HttpRequest, importer: Importer) -> HttpResponse:
    request.session.pop(SESSION_KEY, None)
    uploaded = request.FILES.get("file")
    if uploaded is None:
        return _page(request, importer, message=FILE_TYPE)
    try:
        file_kind = FileKind(PurePath(uploaded.name or "").suffix.lower().removeprefix("."))
    except ValueError:
        return _page(request, importer, message=FILE_TYPE)
    if uploaded.size is not None and uploaded.size > MAX_BYTES:
        return _page(request, importer, message=TOO_LARGE)
    data = uploaded.read(MAX_BYTES + 1)
    try:
        preview = preview_import(
            importer.module, mode=request_mode(request), file_kind=file_kind, data=data
        )
    except FileError as error:
        return _page(request, importer, message=error.message)
    request.session[SESSION_KEY] = {
        "module": importer.module,
        "file_kind": file_kind.value,
        "text_b64": base64.b64encode(data).decode("ascii"),
        "sha256": sha256(data).hexdigest(),
        "at": clock.now().isoformat(),
    }
    return _page(request, importer, preview=preview)


def _waiting(request: HttpRequest, module: str, *, now: datetime) -> tuple[FileKind, bytes] | None:
    stored = request.session.get(SESSION_KEY)
    if not isinstance(stored, dict) or stored.get("module") != module:
        return None
    try:
        age = now - datetime.fromisoformat(stored["at"])
        if age < timedelta(0) or age >= WAIT:
            return None
        data = base64.b64decode(stored["text_b64"], validate=True)
        if sha256(data).hexdigest() != stored["sha256"]:
            return None
        return FileKind(stored["file_kind"]), data
    except KeyError, TypeError, ValueError, binascii.Error:
        return None


def _confirm(request: HttpRequest, importer: Importer) -> HttpResponse:
    now = clock.now()
    waiting = _waiting(request, importer.module, now=now)
    if waiting is None:
        request.session.pop(SESSION_KEY, None)
        return _page(request, importer, message=GONE)
    file_kind, data = waiting
    chosen = {
        int(raw)
        for raw in request.POST.getlist("chosen")
        if len(raw) <= len(str(MAX_BYTES)) and raw.isascii() and raw.isdecimal()
    }
    mode = request_mode(request)
    try:
        result = run_import(
            importer.module,
            mode=mode,
            now=now,
            file_kind=file_kind,
            data=data,
            chosen=chosen,
            fingerprint=request.POST.get("fingerprint", ""),
        )
    except PreviewChanged as error:
        return _page(request, importer, preview=error.preview, message=error.public_message)
    except (ImportHasErrors, RowWriteFailed) as error:
        return _page(request, importer, preview=error.preview)
    except NothingChosen as error:
        return _page(request, importer, preview=error.preview, message=error.public_message)
    request.session.pop(SESSION_KEY, None)
    return _page(request, importer, message=result.message, success=True)


def import_view(request: HttpRequest, module: str) -> HttpResponse:
    importer = _importer(module)
    if request.method == "GET":
        return _page(request, importer)
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    match request.POST.get("action"):
        case "preview":
            return _upload(request, importer)
        case "import":
            return _confirm(request, importer)
        case "cancel":
            request.session.pop(SESSION_KEY, None)
            return _page(request, importer, message="Đã hủy, chưa ghi gì.")
        case _:
            return _page(request, importer)


def template_view(request: HttpRequest, module: str) -> HttpResponse:
    importer = _importer(module)
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    # The registered headings have no commas or line breaks.
    line = ",".join(column.heading for column in importer.columns) + "\r\n"
    response = HttpResponse(line.encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{importer.module}-template.csv"'
    return response


def trash_match_view(request: HttpRequest, module: str, entry_id: UUID) -> HttpResponse:
    """The admin edit pages only accept live entries. Show a trashed match read-only."""
    importer = _importer(module)
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    try:
        entry = get_trashed_entry(entry_id, mode=request_mode(request))
    except EntryNotFound:
        raise Http404 from None
    if entry.kind != importer.kind:
        raise Http404
    return render(
        request,
        "portability/import_trash.html",
        {
            **admin.site.each_context(request),
            "title": "Trong thùng rác",
            "entry": entry,
            "importer": importer,
        },
    )
