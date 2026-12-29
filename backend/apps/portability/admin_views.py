"""Admin upload, preview and confirmation for file imports."""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
from datetime import datetime, timedelta
from pathlib import PurePath

from django.contrib import admin
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import render
from django.urls import reverse

from apps.portability.importers import IMPORTERS, Importer, UnknownModule
from apps.portability.parse import (
    MAX_BYTES,
    MAX_ROWS,
    MIXED_FILES,
    TOO_LARGE,
    TOO_LARGE_MARKDOWN,
    FileError,
    FileKind,
    Upload,
    UploadFile,
    upload_digest,
)
from apps.portability.selectors import Preview, preview_import
from apps.portability.services import (
    ImportHasErrors,
    NothingChosen,
    PreviewChanged,
    RowWriteFailed,
    run_import,
)
from apps.vault.services import clock
from shared.privacy import request_mode

SESSION_KEY = "portability_import"
WAIT = timedelta(minutes=30)
GONE = "Hết thời gian chờ (30 phút) hoặc file đã được nhập. Tải file lên lại."
CANCELLED = "Đã hủy, chưa ghi gì."
FILE_TYPE = "Chỉ nhận file .csv, .json hoặc .md."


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
    headings = ("Tên", "Tên khác", "Định dạng", "Trạng thái")
    example = {
        column.heading: column.example for column in importer.columns if column.heading in headings
    }
    fields = [
        f"{key}: {json.dumps(value, ensure_ascii=False)}"
        for key, value in example.items()
        if key != "Tên"
    ]
    body = next(
        column.example for column in importer.columns if column.heading == importer.long_text
    )
    markdown_example = "\n".join(("---", *fields, "---", f"# {example['Tên']}", "", body))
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
            "markdown_example": markdown_example,
            "change_url": f"admin:{app}_{model}_change",
            "list_url": reverse(f"admin:{app}_{model}_changelist"),
        },
    )


def _read_upload(request: HttpRequest) -> Upload:
    uploaded = request.FILES.getlist("file")
    if not uploaded:
        raise FileError(FILE_TYPE)
    extensions = {PurePath(file.name or "").suffix.lower().removeprefix(".") for file in uploaded}
    if len(uploaded) > 1 and extensions != {FileKind.MARKDOWN.value}:
        raise FileError(MIXED_FILES)
    try:
        file_kind = FileKind(next(iter(extensions)))
    except ValueError:
        raise FileError(FILE_TYPE) from None
    too_large = TOO_LARGE_MARKDOWN if file_kind is FileKind.MARKDOWN else TOO_LARGE
    if len(uploaded) > MAX_ROWS or sum(file.size or 0 for file in uploaded) > MAX_BYTES:
        raise FileError(too_large)
    remaining = MAX_BYTES
    files = []
    for file in uploaded:
        data = file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise FileError(too_large)
        files.append(UploadFile(file.name or "", data))
    return Upload(file_kind, tuple(files))


def _upload(request: HttpRequest, importer: Importer) -> HttpResponse:
    request.session.pop(SESSION_KEY, None)
    try:
        upload = _read_upload(request)
        preview = preview_import(importer.module, mode=request_mode(request), upload=upload)
    except FileError as error:
        return _page(request, importer, message=error.message)
    request.session[SESSION_KEY] = {
        "module": importer.module,
        "file_kind": upload.file_kind.value,
        "files": [
            {"name": file.name, "b64": base64.b64encode(file.data).decode("ascii")}
            for file in upload.files
        ],
        "sha256": upload_digest(upload),
        "at": clock.now().isoformat(),
    }
    return _page(request, importer, preview=preview)


def _waiting(request: HttpRequest, module: str, *, now: datetime) -> Upload | None:
    stored = request.session.get(SESSION_KEY)
    if not isinstance(stored, dict) or stored.get("module") != module:
        return None
    try:
        age = now - datetime.fromisoformat(stored["at"])
        if age < timedelta(0) or age >= WAIT:
            return None
        files = stored["files"]
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_ROWS:
            return None
        upload = Upload(
            FileKind(stored["file_kind"]),
            tuple(
                UploadFile(file["name"], base64.b64decode(file["b64"], validate=True))
                for file in files
            ),
        )
        return upload if upload_digest(upload) == stored["sha256"] else None
    except KeyError, TypeError, ValueError, binascii.Error:
        return None


def _confirm(request: HttpRequest, importer: Importer) -> HttpResponse:
    now = clock.now()
    waiting = _waiting(request, importer.module, now=now)
    if waiting is None:
        request.session.pop(SESSION_KEY, None)
        return _page(request, importer, message=GONE)
    chosen: set[int] = set()
    for raw in request.POST.getlist("chosen"):
        try:
            number = int(raw)
        except ValueError:
            continue
        # Blank records consume row numbers, so these can exceed MAX_ROWS.
        if 1 <= number <= MAX_BYTES:
            chosen.add(number)
    mode = request_mode(request)
    try:
        result = run_import(
            importer.module,
            mode=mode,
            now=now,
            upload=waiting,
            chosen=chosen,
            fingerprint=request.POST.get("fingerprint", ""),
        )
    except PreviewChanged as error:
        # The PIN ended meanwhile: the NSFW notice says what to do, and "Nhập" is off.
        message = "" if error.preview.nsfw_count else error.public_message
        return _page(request, importer, preview=error.preview, message=message)
    except (ImportHasErrors, RowWriteFailed) as error:
        return _page(request, importer, preview=error.preview)
    except NothingChosen as error:
        return _page(request, importer, preview=error.preview, message=error.public_message)
    except FileError as error:
        request.session.pop(SESSION_KEY, None)
        return _page(request, importer, message=error.message)
    request.session.pop(SESSION_KEY, None)
    return _page(request, importer, message=result.message, success=True)


def _show_waiting(request: HttpRequest, importer: Importer) -> HttpResponse:
    """The page, with the preview of the file that waits for it, if any: after the PIN page
    the owner is back here and uploads nothing twice."""
    waiting = _waiting(request, importer.module, now=clock.now())
    if waiting is None:
        return _page(request, importer)
    try:
        preview = preview_import(importer.module, mode=request_mode(request), upload=waiting)
    except FileError as error:
        return _page(request, importer, message=error.message)
    return _page(request, importer, preview=preview)


def import_view(request: HttpRequest, module: str) -> HttpResponse:
    importer = _importer(module)
    if request.method == "GET":
        return _show_waiting(request, importer)
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    match request.POST.get("action"):
        case "preview":
            return _upload(request, importer)
        case "import":
            return _confirm(request, importer)
        case "cancel":
            request.session.pop(SESSION_KEY, None)
            return _page(request, importer, message=CANCELLED)
        case _:
            return _page(request, importer)


def template_view(request: HttpRequest, module: str) -> HttpResponse:
    importer = _importer(module)
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    line = io.StringIO(newline="")
    csv.writer(line).writerow([column.heading for column in importer.columns])
    response = HttpResponse(
        line.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8"
    )
    response["Content-Disposition"] = f'attachment; filename="{importer.module}-template.csv"'
    return response
