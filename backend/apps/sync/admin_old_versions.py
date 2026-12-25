"""The pages "Xem bản cũ" (docs/modules/sync.md → Looking into a backup (S9a), Taking an old
version back (S9b)): this machine's backups, what is gone or changed since one of them, and one
record then and now (with taking back into a record still here). `MachineAdmin.get_urls` lists
them. A backup holds NSFW entries too, so each page needs the PIN; an address holds a backup's
time, a kind of record and an id, never a name; the search and choices are posted."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any, Concatenate
from uuid import UUID

from django.apps import apps as django_apps
from django.contrib import admin, messages
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_safe

from apps.sync import comparison, services
from apps.sync.old_versions import OldVersion, State, differences, entry_name_now, old_version
from apps.vault import services as vault
from apps.vault.admin_kit import pin_page
from apps.vault.selectors import ENTRY_ENTITY
from shared.privacy import PrivacyMode, request_mode, still_private

_LINES_A_PAGE = 50
_PICK = "pick-"
_STATES = {State.GONE: "Đã mất", State.TRASHED: "Trong thùng rác", State.CHANGED: "Đã đổi"}
_SENTENCES = {
    State.GONE: "Mục này không còn trên máy này.",
    State.TRASHED: "Mục này đang ở trong thùng rác.",
    State.CHANGED: "Các dòng tô màu là chỗ khác nhau.",
    State.EQUAL: "Nội dung khi đó giống hệt bây giờ.",
    State.NEW: "Khi đó chưa có mục này.",
}


def _only_with_pin[**P](
    view: Callable[Concatenate[HttpRequest, P], HttpResponse],
) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
    """Ask for the PIN before anything is read. Opening a backup takes seconds: whether the PIN
    still holds when the page is ready, `PrivacyModeMiddleware` asks, as for every page."""

    @wraps(view)
    @sensitive_variables()
    def with_pin(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        if request_mode(request) is not PrivacyMode.PRIVATE:
            return pin_page(request)
        answer = view(request, *args, **kwargs)
        if isinstance(answer, TemplateResponse):
            # A template that fails: its frames, in an error report, hold the names it shows.
            with services.fixed_texts():
                answer.render()
        return answer

    return with_pin


@require_safe
@_only_with_pin
def backups_view(request: HttpRequest) -> TemplateResponse:
    return _backups_page(request)


@require_safe
@_only_with_pin
@sensitive_variables()
def entry_backups_view(request: HttpRequest, entry_id: UUID) -> TemplateResponse:
    """The backups to compare one entry with."""
    if entry_name_now(entry_id, mode=request_mode(request)) is None:
        raise Http404
    return _backups_page(request, entry_id=entry_id)


@sensitive_post_parameters("q")
@require_http_methods(["GET", "HEAD", "POST"])
@_only_with_pin
@sensitive_variables()
def differences_view(request: HttpRequest, stamp: str) -> TemplateResponse:
    """What is gone or changed since one backup."""
    mode, search = request_mode(request), request.POST.get("q", "").strip()
    try:
        opened = services.open_backup(stamp, mode=mode, now=vault.clock.now())
        found = differences(opened, mode=mode, search=search)
    except services.BackupError as refused:
        return _backups_page(request, error=str(refused))
    page = Paginator(found.lines, _LINES_A_PAGE).get_page(request.POST.get("page"))
    context = {
        "stamp": stamp,
        "local_time": opened.local_time,
        "found": found,
        "has_differences": found.gone or found.trashed or found.changed,
        "q": search,
        "page": page,
        "lines": [(_STATES[line.state], line) for line in page],
    }
    return _page(request, "sync/old_list.html", context)


def _seen_now(request: HttpRequest) -> services.SeenNow:
    """What the page showed of the record here now; ValueError on a bad or missing rev or id."""
    raw_lost = request.POST.get("here_lost", "")
    lost = frozenset(UUID(part) for part in raw_lost.split(",")) if raw_lost else frozenset()
    return services.SeenNow(
        rev=UUID(request.POST.get("here_rev", "")),
        nsfw=request.POST.get("here_nsfw") == "1",
        lost=lost,
    )


def _picks(request: HttpRequest) -> dict[str, services.Side]:
    """The side of each choice, from the form; ValueError on an unknown side."""
    return {
        name.removeprefix(_PICK): services.Side(request.POST[name])
        for name in request.POST
        if name.startswith(_PICK)
    }


@require_http_methods(["GET", "HEAD", "POST"])
@_only_with_pin
@sensitive_variables()
def record_view(request: HttpRequest, stamp: str, entity: str, entity_id: UUID) -> HttpResponse:
    """One record, then and now; POST takes chosen fields of the backup back."""
    mode = request_mode(request)
    try:
        opened = services.open_backup(stamp, mode=mode, now=vault.clock.now())
    except services.BackupError as refused:
        entry_id = entity_id if entity == ENTRY_ENTITY else None
        return _backups_page(request, entry_id=entry_id, error=str(refused))

    error = ""
    bad_form = False
    not_allowed: services.TakeBackNotAllowed | None = None
    chosen_there: set[str] | None = None
    if request.method == "POST":
        try:
            seen, picks = _seen_now(request), _picks(request)
        except ValueError:
            bad_form = True
        else:
            try:
                model_label = services.take_back(
                    opened,
                    entity,
                    entity_id,
                    picks=picks,
                    seen=seen,
                    mode=mode,
                    still_private=lambda: still_private(request),
                    now=vault.clock.now(),
                )
            except services.PinEnded:
                return HttpResponseRedirect(request.path)
            except services.RecordGone:
                pass
            except services.TakeBackStale as stale:
                error = stale.public_message
            except services.TakeBackNotAllowed as refused:
                not_allowed = refused
            except services.TakeBackError as refused:
                error = refused.public_message
                chosen_there = {
                    choice for choice, side in picks.items() if side is services.Side.THERE
                }
            else:
                messages.success(request, "Đã lấy lại bản cũ.")
                target = _own_page_for(request, model_label, entity_id) or request.path
                return HttpResponseRedirect(target)

    try:
        version = old_version(opened, entity, entity_id, mode=mode)
    except services.BackupError as refused:
        entry_id = entity_id if entity == ENTRY_ENTITY else None
        return _backups_page(request, entry_id=entry_id, error=str(refused))
    if version is None:
        raise Http404
    if bad_form and version.can_take_back:
        error = services.TakeBackStale.public_message
    elif not_allowed is not None and version.why_not != not_allowed.reason:
        error = not_allowed.public_message
    choices = comparison.choices_of(version.rows)
    is_entry_here = entity == ENTRY_ENTITY and version.state is not State.GONE
    context = {
        "stamp": stamp,
        "local_time": opened.local_time,
        "then_title": f"Lúc {opened.local_time:%d/%m/%Y %H:%M}",
        "version": version,
        "sentence": _SENTENCES[version.state],
        "is_gone": version.state is State.GONE,
        # On one side only every row differs, and a mark on all of them says nothing.
        "marks_rows": version.state not in (State.GONE, State.NEW),
        "own_page": _own_page(request, version, entity_id),
        "entry_id": entity_id if is_entry_here else None,
        "error": error,
        "here_lost": ",".join(sorted(str(pk) for pk in version.lost_links)),
        "chosen_there": choices if chosen_there is None else chosen_there,
        "has_choices": bool(choices),
        "why_not_text": (
            comparison.WHY_NOT_TEXTS[version.why_not] if version.why_not is not None else ""
        ),
    }
    return _page(request, "sync/old_record.html", context)


@sensitive_variables()
def _own_page(request: HttpRequest, version: OldVersion, record_id: UUID) -> str:
    """The address of the record's own page, if it has one that opens; else empty."""
    if not version.is_open_here:
        return ""
    return _own_page_for(request, version.model, record_id)


@sensitive_variables()
@services.fixed_texts()  # it runs the admin code of any module
def _own_page_for(request: HttpRequest, model_label: str, record_id: UUID) -> str:
    try:
        model = django_apps.get_model(model_label)
    except LookupError, ValueError:  # a kind of entry that a newer app made
        return ""
    if not admin.site.is_registered(model):
        return ""
    if admin.site.get_model_admin(model).get_object(request, str(record_id)) is None:
        return ""
    page = f"admin:{model._meta.app_label}_{model._meta.model_name}_change"
    return reverse(page, args=[record_id])


@sensitive_variables()
def _backups_page(
    request: HttpRequest, *, entry_id: UUID | None = None, error: str = ""
) -> TemplateResponse:
    """The backups to choose from, for one entry when it is here; also where an opening that failed
    says why."""
    mode = request_mode(request)
    name = None if entry_id is None else entry_name_now(entry_id, mode=mode)
    backups: list[services.BackupFile] = []
    try:
        backups = services.own_backups(mode=mode)
    except services.BackupError as refused:
        error = error or str(refused)
    context = {
        "backups": backups,
        "error": error,
        "name": name,
        "entity": ENTRY_ENTITY,
        "entry_id": None if name is None else entry_id,
    }
    return _page(request, "sync/old_backups.html", context)


@sensitive_variables()
def _page(request: HttpRequest, template: str, context: dict[str, Any]) -> TemplateResponse:
    # `answers_get`: the way back from the PIN page holds after a search too (`base_site.html`).
    common = {**admin.site.each_context(request), "title": "Bản cũ", "answers_get": True}
    return TemplateResponse(request, template, common | context)
