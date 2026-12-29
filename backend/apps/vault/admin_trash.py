"""The admin page "Thùng rác" (docs/modules/vault.md → Slice 6 → The page "Thùng rác").

Reads go through `trash_kinds` (backed by selectors) with `request_mode(request)`, and
writes go through `trash_kinds` (backed by services). Ids and stale tokens travel in POST
bodies only; URLs carry at most `kind` and `page`, and `<title>` is fixed to "Thùng rác".
"""

from __future__ import annotations

import re
from urllib.parse import urlencode
from uuid import UUID

from django.contrib import admin, messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST, require_safe

from apps.vault import services, trash_kinds
from apps.vault.admin_kit import PAGE_MODE_FIELD, STALE_CHECK_FIELD, check_page_mode
from apps.vault.selectors import NotFoundError, VaultError
from shared.privacy import handle_as_public, request_mode

PAGE_SIZE = 100

PAGE_TITLE = "Thùng rác"
EMPTY_MESSAGE = "Thùng rác trống."
ITEM_STALE_MESSAGE = "Mục này vừa thay đổi. Xem lại Thùng rác rồi bấm lại."
TRASH_STALE_MESSAGE = "Thùng rác vừa thay đổi. Xem lại rồi bấm lại."
PURGED_MESSAGE = "Đã xóa hẳn."
EMPTIED_MESSAGE = "Đã dọn thùng rác."
EMPTY_FILTERED_REFUSED = "Chỉ dọn thùng rác khi đang xem tất cả loại."

_SAFE_KIND_RE = re.compile(r"[a-zA-Z0-9_.-]{1,100}")


def restored_message(name: str) -> str:
    return f"Đã khôi phục “{name}”."


def confirm_delete_message(
    name: str, kind_label: str, *, source: str = trash_kinds.ENTRY_TRASH_KEY
) -> str:
    custom = trash_kinds.item_delete_question(source)
    if custom is not None:
        return custom
    clauses = trash_kinds.entry_delete_clauses() if source == trash_kinds.ENTRY_TRASH_KEY else ()
    extra = f", {', '.join(clauses)}" if clauses else ""
    return (
        f"Xóa hẳn “{name}” ({kind_label})? Mọi thứ thuộc về nó cũng mất{extra}, không lấy lại được."
    )


def confirm_empty_message(count: int) -> str:
    clauses = trash_kinds.empty_delete_clauses()
    if clauses:
        return (
            f"Xóa hẳn cả {count} mục đang hiện trong Thùng rác (mọi trang)? "
            f"{', '.join(clauses)}, không lấy lại được."
        )
    return f"Xóa hẳn cả {count} mục đang hiện trong Thùng rác (mọi trang)? Không lấy lại được."


def emptied_partial_message(refused: int) -> str:
    return f"Đã dọn thùng rác, trừ {refused} mục chưa xóa được."


def _parse_page(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        return 1
    return value if value >= 1 else 1


def _parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _clean_kind(raw: str) -> str:
    value = raw.strip()
    return value if _SAFE_KIND_RE.fullmatch(value) else ""


def _list_url(*, kind: str = "", page: int = 1) -> str:
    params: dict[str, str] = {}
    safe_kind = _clean_kind(kind)
    if safe_kind:
        params["kind"] = safe_kind
    if page > 1:
        params["page"] = str(page)
    base = reverse("trash:list")
    return f"{base}?{urlencode(params)}" if params else base


def _return_params(request: HttpRequest) -> tuple[str, int]:
    kind = _clean_kind(request.POST.get("return_kind", ""))
    page = _parse_page(request.POST.get("return_page", ""))
    return kind, page


def _check_post_mode(request: HttpRequest, *, back_to: str) -> HttpResponse | None:
    if PAGE_MODE_FIELD not in request.POST:
        # Unknown/missing page mode fails closed to PUBLIC.
        handle_as_public(request)
        return None
    return check_page_mode(request, back_to=back_to)


@sensitive_variables()
def list_view(request: HttpRequest) -> HttpResponse:
    mode = request_mode(request)
    selected_kind = request.GET.get("kind", "").strip()
    requested_page = _parse_page(request.GET.get("page", ""))

    kind_choices = trash_kinds.present_kinds(mode=mode)
    if selected_kind and selected_kind not in {value for value, _ in kind_choices}:
        return HttpResponseRedirect(reverse("trash:list"))
    page_data = trash_kinds.page_lines(
        mode=mode,
        page=requested_page,
        kind=selected_kind or None,
        page_size=PAGE_SIZE,
    )
    if selected_kind and page_data.total == 0:
        return HttpResponseRedirect(reverse("trash:list"))
    prev_url = _list_url(kind=selected_kind, page=page_data.page - 1) if page_data.page > 1 else ""
    next_url = (
        _list_url(kind=selected_kind, page=page_data.page + 1)
        if page_data.page < page_data.total_pages
        else ""
    )
    context = {
        **admin.site.each_context(request),
        "title": PAGE_TITLE,
        "lines": page_data.lines,
        "kind_choices": kind_choices,
        "selected_kind": selected_kind,
        "page_number": page_data.page,
        "total_pages": page_data.total_pages,
        "prev_url": prev_url,
        "next_url": next_url,
        "show_empty_button": not selected_kind and page_data.total > 0,
        "empty_text": EMPTY_MESSAGE,
        "page_mode_field": PAGE_MODE_FIELD,
        "stale_check_field": STALE_CHECK_FIELD,
    }
    return TemplateResponse(request, "vault/trash_list.html", context)


def _posted_target(request: HttpRequest) -> tuple[trash_kinds.TrashKind | None, UUID | None, str]:
    kind_handler = trash_kinds.get_kind(request.POST.get("trash_kind", ""))
    item_id = _parse_uuid(request.POST.get("id", ""))
    token = request.POST.get(STALE_CHECK_FIELD, "")
    return kind_handler, item_id, token


@sensitive_variables()
def restore_view(request: HttpRequest) -> HttpResponse:
    return_kind, return_page = _return_params(request)
    back_url = _list_url(kind=return_kind, page=return_page)
    refused = _check_post_mode(request, back_to=back_url)
    if refused is not None:
        return refused

    mode = request_mode(request)
    kind_handler, item_id, token = _posted_target(request)
    if kind_handler is None or item_id is None or not token:
        messages.warning(request, ITEM_STALE_MESSAGE)
        return HttpResponseRedirect(back_url)

    with transaction.atomic():
        line = kind_handler.get_line(item_id, mode=mode)
        if line is None or line.token != token:
            messages.warning(request, ITEM_STALE_MESSAGE)
            return HttpResponseRedirect(back_url)
        try:
            kind_handler.restore(item_id, mode=mode, now=services.clock.now())
        except NotFoundError:
            messages.warning(request, ITEM_STALE_MESSAGE)
            return HttpResponseRedirect(back_url)
        except VaultError as error:
            messages.error(request, error.public_message)
            return HttpResponseRedirect(back_url)

    messages.success(request, restored_message(line.name))
    return HttpResponseRedirect(back_url)


@sensitive_variables()
def confirm_delete_view(request: HttpRequest) -> HttpResponse:
    return_kind, return_page = _return_params(request)
    back_url = _list_url(kind=return_kind, page=return_page)
    refused = _check_post_mode(request, back_to=back_url)
    if refused is not None:
        return refused

    mode = request_mode(request)
    kind_handler, item_id, token = _posted_target(request)
    if kind_handler is None or item_id is None or not token:
        messages.warning(request, ITEM_STALE_MESSAGE)
        return HttpResponseRedirect(back_url)

    with transaction.atomic():
        line = kind_handler.get_line(item_id, mode=mode)
        if line is None or line.token != token:
            messages.warning(request, ITEM_STALE_MESSAGE)
            return HttpResponseRedirect(back_url)
        delete_token = kind_handler.purge_token(item_id, mode=mode)
        if delete_token is None:
            messages.warning(request, ITEM_STALE_MESSAGE)
            return HttpResponseRedirect(back_url)

    context = {
        **admin.site.each_context(request),
        "title": PAGE_TITLE,
        "question": confirm_delete_message(line.name, line.kind_label, source=line.source),
        "line": line,
        "delete_token": delete_token,
        "back_url": back_url,
        "return_kind": return_kind,
        "return_page": return_page if return_page > 1 else "",
        "page_mode_field": PAGE_MODE_FIELD,
        "stale_check_field": STALE_CHECK_FIELD,
    }
    return TemplateResponse(request, "vault/trash_confirm_delete.html", context)


@sensitive_variables()
def delete_view(request: HttpRequest) -> HttpResponse:
    return_kind, return_page = _return_params(request)
    back_url = _list_url(kind=return_kind, page=return_page)
    refused = _check_post_mode(request, back_to=back_url)
    if refused is not None:
        return refused

    mode = request_mode(request)
    kind_handler, item_id, token = _posted_target(request)
    if kind_handler is None or item_id is None or not token:
        messages.warning(request, ITEM_STALE_MESSAGE)
        return HttpResponseRedirect(back_url)

    with transaction.atomic():
        expected = kind_handler.purge_token(item_id, mode=mode)
        if expected is None or expected != token:
            messages.warning(request, ITEM_STALE_MESSAGE)
            return HttpResponseRedirect(back_url)
        try:
            kind_handler.purge(item_id, mode=mode)
        except NotFoundError:
            messages.warning(request, ITEM_STALE_MESSAGE)
            return HttpResponseRedirect(back_url)
        except VaultError as error:
            messages.error(request, error.public_message)
            return HttpResponseRedirect(back_url)

    messages.success(request, PURGED_MESSAGE)
    return HttpResponseRedirect(back_url)


def _has_kind_filter(request: HttpRequest) -> bool:
    return bool(request.POST.get("kind", "").strip() or request.GET.get("kind", "").strip())


def confirm_empty_view(request: HttpRequest) -> HttpResponse:
    back_url = reverse("trash:list")
    refused = _check_post_mode(request, back_to=back_url)
    if refused is not None:
        return refused
    if _has_kind_filter(request):
        return HttpResponseBadRequest(
            EMPTY_FILTERED_REFUSED, content_type="text/plain; charset=utf-8"
        )

    mode = request_mode(request)
    with transaction.atomic():
        summary = trash_kinds.combined_summary(mode=mode)
    if summary.count == 0:
        messages.warning(request, TRASH_STALE_MESSAGE)
        return HttpResponseRedirect(back_url)

    context = {
        **admin.site.each_context(request),
        "title": PAGE_TITLE,
        "question": confirm_empty_message(summary.count),
        "summary": summary,
        "back_url": back_url,
        "page_mode_field": PAGE_MODE_FIELD,
        "stale_check_field": STALE_CHECK_FIELD,
    }
    return TemplateResponse(request, "vault/trash_confirm_empty.html", context)


def empty_view(request: HttpRequest) -> HttpResponse:
    back_url = reverse("trash:list")
    refused = _check_post_mode(request, back_to=back_url)
    if refused is not None:
        return refused
    if _has_kind_filter(request):
        return HttpResponseBadRequest(
            EMPTY_FILTERED_REFUSED, content_type="text/plain; charset=utf-8"
        )

    mode = request_mode(request)
    posted_token = request.POST.get(STALE_CHECK_FIELD, "")
    with transaction.atomic():
        summary = trash_kinds.combined_summary(mode=mode)
        if summary.count == 0 or not posted_token or posted_token != summary.token:
            messages.warning(request, TRASH_STALE_MESSAGE)
            return HttpResponseRedirect(back_url)
        refused_count = trash_kinds.empty_trash(mode=mode)

    if refused_count > 0:
        messages.warning(request, emptied_partial_message(refused_count))
    else:
        messages.success(request, EMPTIED_MESSAGE)
    return HttpResponseRedirect(back_url)


app_name = "trash"
urlpatterns = [
    path("", admin.site.admin_view(require_safe(list_view)), name="list"),
    path("restore/", admin.site.admin_view(require_POST(restore_view)), name="restore"),
    path(
        "delete/confirm/",
        admin.site.admin_view(require_POST(confirm_delete_view)),
        name="confirm_delete",
    ),
    path("delete/", admin.site.admin_view(require_POST(delete_view)), name="delete"),
    path(
        "empty/confirm/",
        admin.site.admin_view(require_POST(confirm_empty_view)),
        name="confirm_empty",
    ),
    path("empty/", admin.site.admin_view(require_POST(empty_view)), name="empty"),
]
