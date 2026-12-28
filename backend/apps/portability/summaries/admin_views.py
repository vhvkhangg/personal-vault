"""Admin views for AI summaries: prompt builder, paste/file preview, confirm, and downloads
(docs/modules/work-parts.md → Summaries with an AI)."""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import PurePath
from typing import Any
from uuid import UUID

from django.contrib import admin
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import render
from django.urls import reverse

from apps.portability.admin_views import CANCELLED, GONE, WAIT
from apps.portability.markdown import NO_UTF8
from apps.portability.parse import MAX_BYTES
from apps.portability.selectors import CrossSiteExportRefused
from apps.portability.summaries.selectors import (
    SummaryPreview,
    build_prompt,
    download_prompt,
    export_summaries,
    load_summary_work,
    preview_summaries,
)
from apps.portability.summaries.services import (
    EverythingSame,
    SummaryHasErrors,
    SummaryNothingChosen,
    SummaryPreviewChanged,
    SummaryWriteFailed,
    import_summaries,
)
from apps.portability.summaries.text import PromptScope
from apps.portability.summaries.works import (
    InvalidPartRange,
    StoredWork,
    TooManyPromptParts,
    WorkText,
)
from apps.vault.admin_kit import check_page_mode
from apps.vault.selectors import NotFoundError
from apps.vault.services import clock
from shared.privacy import PrivacyMode, request_mode

SESSION_KEY = "portability_summaries"

NEITHER = "Dán câu trả lời của AI hoặc chọn một file .md."
BOTH = "Chỉ dán chữ hoặc chọn file, không làm cả hai."
TOO_LARGE = "Bài quá lớn. Tối đa 2 MB mỗi lần."
BAD_FILE = "Chỉ nhận một file .md."
EVERYTHING_SAME = EverythingSame.public_message


class _InputError(ValueError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _read_input(request: HttpRequest) -> str:
    pasted = request.POST.get("pasted", "")
    uploaded = request.FILES.getlist("file")
    has_paste = bool(pasted.strip())
    has_file = bool(uploaded)
    if has_paste and has_file:
        raise _InputError(BOTH)
    if not has_paste and not has_file:
        raise _InputError(NEITHER)
    if has_file:
        if len(uploaded) > 1 or PurePath(uploaded[0].name or "").suffix.lower() != ".md":
            raise _InputError(BAD_FILE)
        if (uploaded[0].size or 0) > MAX_BYTES:
            raise _InputError(TOO_LARGE)
        data: bytes = uploaded[0].read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise _InputError(TOO_LARGE)
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise _InputError(NO_UTF8) from None
    if len(pasted.encode("utf-8")) > MAX_BYTES:
        raise _InputError(TOO_LARGE)
    return pasted


def _waiting(
    request: HttpRequest, entry_id: UUID, *, mode: PrivacyMode, now: datetime
) -> str | None:
    stored = request.session.get(SESSION_KEY)
    if not isinstance(stored, dict):
        return None
    if stored.get("entry_id") != str(entry_id) or stored.get("mode") != mode.value:
        return None
    try:
        age = now - datetime.fromisoformat(stored["at"])
        if age < timedelta(0) or age >= WAIT:
            return None
        text = stored["text"]
        if not isinstance(text, str):
            return None
        return text if sha256(text.encode("utf-8")).hexdigest() == stored["sha256"] else None
    except KeyError, TypeError, ValueError:
        return None


def _pop_if_matching(request: HttpRequest, entry_id: UUID, *, mode: PrivacyMode) -> None:
    stored = request.session.get(SESSION_KEY)
    if not isinstance(stored, dict):
        request.session.pop(SESSION_KEY, None)
        return
    if stored.get("entry_id") == str(entry_id) and stored.get("mode") == mode.value:
        request.session.pop(SESSION_KEY, None)


def _parse_scope(raw: str | None, default: PromptScope) -> PromptScope:
    if raw == PromptScope.WHOLE.value:
        return PromptScope.WHOLE
    if raw == PromptScope.PARTS.value:
        return PromptScope.PARTS
    return default


def _render_page(
    request: HttpRequest,
    work_text: WorkText,
    work: StoredWork,
    *,
    mode: PrivacyMode,
    scope: PromptScope | None = None,
    first_text: str | None = None,
    last_text: str | None = None,
    pasted: str = "",
    preview: SummaryPreview | None = None,
    message: str = "",
    success: bool = False,
    import_error: str = "",
    prompt_error: str = "",
) -> HttpResponse:
    chosen_scope = work.default_scope if scope is None else scope
    default_first, default_last = work.default_range or ("", "")
    shown_first = default_first if first_text is None else first_text
    shown_last = default_last if last_text is None else last_text
    prompt_text = ""
    if not prompt_error:
        try:
            prompt = build_prompt(
                work.entry_id,
                mode=mode,
                scope=chosen_scope,
                first_text=shown_first,
                last_text=shown_last,
            )
            prompt_text = prompt.text
        except (InvalidPartRange, TooManyPromptParts) as error:
            prompt_error = error.public_message

    context: dict[str, Any] = {
        **admin.site.each_context(request),
        "title": "Tóm tắt bằng AI",
        "work": work,
        "words": work_text.words,
        "work_url": reverse(work.change_url_name, args=[work.entry_id]),
        "scope": chosen_scope.value,
        "first_text": shown_first,
        "last_text": shown_last,
        "prompt_text": prompt_text,
        "prompt_error": prompt_error,
        "pasted": pasted,
        "preview": preview,
        "message": message,
        "success": success,
        "import_error": import_error,
        "everything_same": EVERYTHING_SAME,
    }
    return render(request, "portability/summaries.html", context)


def _load_or_404(entry_id: UUID, *, mode: PrivacyMode) -> tuple[WorkText, StoredWork]:
    try:
        return load_summary_work(entry_id, mode=mode)
    except NotFoundError:
        raise Http404 from None


def _current_preview(
    request: HttpRequest, entry_id: UUID, *, mode: PrivacyMode
) -> tuple[SummaryPreview | None, str]:
    waiting = _waiting(request, entry_id, mode=mode, now=clock.now())
    if waiting is None:
        return None, ""
    preview = preview_summaries(entry_id, mode=mode, text=waiting)
    return preview, waiting if preview.errors else ""


def page_view(request: HttpRequest, entry_id: UUID) -> HttpResponse:
    if request.method == "POST":
        refused = check_page_mode(request, back_to=reverse("summaries:page", args=[entry_id]))
        if refused is not None:
            return refused
    elif request.method != "GET":
        return HttpResponseNotAllowed(["GET", "POST"])

    mode = request_mode(request)
    work_text, work = _load_or_404(entry_id, mode=mode)

    if request.method == "GET":
        preview, pasted_waiting = _current_preview(request, entry_id, mode=mode)
        return _render_page(
            request,
            work_text,
            work,
            mode=mode,
            pasted=pasted_waiting,
            preview=preview,
        )

    match request.POST.get("action"):
        case "prompt":
            scope = _parse_scope(request.POST.get("scope"), work.default_scope)
            preview, pasted_waiting = _current_preview(request, entry_id, mode=mode)
            return _render_page(
                request,
                work_text,
                work,
                mode=mode,
                scope=scope,
                first_text=request.POST.get("from_place", ""),
                last_text=request.POST.get("to_place", ""),
                pasted=pasted_waiting,
                preview=preview,
            )
        case "preview":
            pasted = request.POST.get("pasted", "")
            try:
                text = _read_input(request)
            except _InputError as error:
                _pop_if_matching(request, entry_id, mode=mode)
                return _render_page(
                    request, work_text, work, mode=mode, pasted=pasted, import_error=error.message
                )
            preview = preview_summaries(entry_id, mode=mode, text=text)
            if preview.errors:
                _pop_if_matching(request, entry_id, mode=mode)
                return _render_page(
                    request, work_text, work, mode=mode, pasted=pasted, preview=preview
                )
            request.session[SESSION_KEY] = {
                "entry_id": str(entry_id),
                "mode": mode.value,
                "text": text,
                "sha256": sha256(text.encode("utf-8")).hexdigest(),
                "at": clock.now().isoformat(),
            }
            return _render_page(request, work_text, work, mode=mode, preview=preview)
        case "import":
            now = clock.now()
            waiting = _waiting(request, entry_id, mode=mode, now=now)
            if waiting is None:
                _pop_if_matching(request, entry_id, mode=mode)
                return _render_page(request, work_text, work, mode=mode, message=GONE)
            try:
                result = import_summaries(
                    entry_id,
                    mode=mode,
                    now=now,
                    text=waiting,
                    chosen=request.POST.getlist("chosen"),
                    fingerprint=request.POST.get("fingerprint", ""),
                )
            except (
                SummaryPreviewChanged,
                SummaryNothingChosen,
                EverythingSame,
                SummaryHasErrors,
            ) as error:
                return _render_page(
                    request,
                    work_text,
                    work,
                    mode=mode,
                    pasted=waiting if error.preview.errors else "",
                    preview=error.preview,
                    message=error.public_message,
                )
            except SummaryWriteFailed as error:
                return _render_page(
                    request,
                    work_text,
                    work,
                    mode=mode,
                    preview=error.preview,
                    message=error.detail,
                )
            _pop_if_matching(request, entry_id, mode=mode)
            fresh_text, fresh_work = _load_or_404(entry_id, mode=mode)
            return _render_page(
                request,
                fresh_text,
                fresh_work,
                mode=mode,
                message=result.message,
                success=True,
            )
        case "cancel":
            _pop_if_matching(request, entry_id, mode=mode)
            return _render_page(request, work_text, work, mode=mode, message=CANCELLED)
        case _:
            return _render_page(request, work_text, work, mode=mode)


def _markdown_download(text: str, file_name: str) -> HttpResponse:
    response = HttpResponse(text, content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{file_name}"'
    return response


def text_view(request: HttpRequest, entry_id: UUID) -> HttpResponse:
    if request.method == "POST":
        refused = check_page_mode(request, back_to=reverse("summaries:page", args=[entry_id]))
        if refused is not None:
            return refused
        mode = request_mode(request)
        scope_raw = request.POST.get("scope")
        first_text: str | None = request.POST.get("from_place", "")
        last_text: str | None = request.POST.get("to_place", "")
        scope: PromptScope | None = (
            PromptScope(scope_raw)
            if scope_raw in (PromptScope.PARTS.value, PromptScope.WHOLE.value)
            else None
        )
    elif request.method in ("GET", "HEAD"):
        mode = request_mode(request)
        scope = None
        first_text = None
        last_text = None
    else:
        return HttpResponseNotAllowed(["GET", "HEAD", "POST"])

    try:
        downloaded = download_prompt(
            entry_id,
            mode=mode,
            fetch_site=request.headers.get("Sec-Fetch-Site"),
            scope=scope,
            first_text=first_text,
            last_text=last_text,
        )
    except CrossSiteExportRefused as error:
        return HttpResponse(
            error.public_message, status=400, content_type="text/plain; charset=utf-8"
        )
    except NotFoundError:
        raise Http404 from None
    except (InvalidPartRange, TooManyPromptParts) as error:
        work_text, work = _load_or_404(entry_id, mode=mode)
        preview, pasted_waiting = _current_preview(request, entry_id, mode=mode)
        return _render_page(
            request,
            work_text,
            work,
            mode=mode,
            scope=scope,
            first_text=first_text,
            last_text=last_text,
            pasted=pasted_waiting,
            preview=preview,
            prompt_error=error.public_message,
        )
    return _markdown_download(downloaded.text, downloaded.file_name)


def export_view(request: HttpRequest, entry_id: UUID) -> HttpResponse:
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    try:
        exported = export_summaries(
            entry_id,
            mode=request_mode(request),
            fetch_site=request.headers.get("Sec-Fetch-Site"),
        )
    except CrossSiteExportRefused as error:
        return HttpResponse(
            error.public_message, status=400, content_type="text/plain; charset=utf-8"
        )
    except NotFoundError:
        raise Http404 from None
    return _markdown_download(exported.text, exported.file_name)
