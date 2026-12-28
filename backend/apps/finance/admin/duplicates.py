"""Admin duplicates view mixin for `LedgerEntryAdmin`."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone

from apps.finance import displays, duplicates, services
from apps.finance.models import LedgerEntry
from apps.vault.admin_kit import STALE_CHECK_FIELD, record_token
from shared.ids import made_at
from shared.privacy import request_mode

DUPLICATE_PAGE_LIMIT = 50
DUPLICATES_MARKED_MESSAGE = (
    "Đã ghi là không trùng. Muốn app hỏi lại thì mở một giao dịch trong nhóm và bỏ chọn "
    "“Không trùng”."
)
DUPLICATES_STALE_MESSAGE = (
    "Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa ghi gì. Đây là bản mới nhất: xem lại, rồi bấm “Không trùng” lần nữa nếu đúng."
)
DUPLICATES_DELETE_STALE_MESSAGE = (
    "Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, "
    "nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi bấm “Xóa” lần nữa nếu vẫn cần."
)

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    _LedgerAdminBase = admin.ModelAdmin[LedgerEntry]
else:
    _LedgerAdminBase = object


@dataclass(frozen=True, slots=True)
class _DuplicateRowView:
    date_text: str
    flow_text: str
    wallet_text: str
    category_text: str
    amount_text: str
    note: str
    entered_at: str
    change_url: str
    delete_url: str


@dataclass(frozen=True, slots=True)
class _DuplicateGroupView:
    rows: tuple[_DuplicateRowView, ...]
    entry_ids: str
    token: str


def _group_token(rows: Iterable[LedgerEntry]) -> str:
    return record_token(sorted(rows, key=lambda row: row.pk))


def _parse_entry_ids(raw: str) -> list[UUID] | None:
    ids: list[UUID] = []
    seen: set[UUID] = set()
    for part in raw.split(","):
        try:
            entry_id = UUID(part)
        except ValueError:
            return None
        if entry_id in seen:
            return None
        seen.add(entry_id)
        ids.append(entry_id)
    return ids


def parse_query_uuid(request: HttpRequest, name: str) -> UUID | None:
    raw = request.GET.get(name)
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError:
        return None


class LedgerDuplicatesAdminMixin(_LedgerAdminBase):
    """Adds the possible-duplicates page, changelist count, and stale delete guard."""

    def get_urls(self) -> list[URLPattern]:
        dups = path(
            "duplicates/",
            self.admin_site.admin_view(self.duplicates_view),
            name="finance_ledger_duplicates",
        )
        return [dups, *super().get_urls()]

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        count = duplicates.count_duplicate_groups(mode=request_mode(request))
        return super().changelist_view(request, {"duplicate_count": count, **(extra_context or {})})

    def _duplicate_group_view(self, group: tuple[LedgerEntry, ...]) -> _DuplicateGroupView:
        date_counts = Counter(entry.occurred_on for entry in group)
        token = _group_token(group)
        rows = []
        for entry in group:
            date_text = f"{entry.occurred_on:%d/%m/%Y}"
            if date_counts[entry.occurred_on] > 1:
                date_text = f"{date_text} (cùng ngày)"
            created = made_at(entry.pk)
            entered_at = f"{timezone.localtime(created):%d/%m/%Y %H:%M}" if created else "—"
            rows.append(
                _DuplicateRowView(
                    date_text=date_text,
                    flow_text=entry.get_flow_display(),
                    wallet_text=displays.wallet_text(entry),
                    category_text=displays.category_text(entry),
                    amount_text=displays.amount_text(entry),
                    note=entry.note,
                    entered_at=entered_at,
                    change_url=reverse("admin:finance_ledgerentry_change", args=[entry.pk]),
                    delete_url=(
                        f"{reverse('admin:finance_ledgerentry_delete', args=[entry.pk])}"
                        f"?from=duplicates&group={token}"
                    ),
                )
            )
        return _DuplicateGroupView(
            rows=tuple(rows),
            entry_ids=",".join(str(entry.pk) for entry in group),
            token=token,
        )

    def duplicates_view(self, request: HttpRequest) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            mode = request_mode(request)
            entry_id = parse_query_uuid(request, "entry")
            selected = (
                duplicates.duplicate_group_for(entry_id, mode=mode) if entry_id is not None else ()
            )
            if selected:
                groups: tuple[_DuplicateGroupView, ...] = (self._duplicate_group_view(selected),)
                total = 1
            else:
                found = duplicates.duplicate_groups(mode=mode, limit=DUPLICATE_PAGE_LIMIT)
                groups = tuple(self._duplicate_group_view(group) for group in found.groups)
                total = found.total
            context = {
                **self.admin_site.each_context(request),
                "title": "Giao dịch có thể trùng",
                "groups": groups,
                "total": total,
                "can_change": self.has_change_permission(request),
            }
            return TemplateResponse(request, "finance/ledger_duplicates.html", context)
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        ids = _parse_entry_ids(request.POST.get("entries", ""))
        token = request.POST.get(STALE_CHECK_FIELD)
        marked = False
        if ids and token:
            with transaction.atomic():
                rows = list(self.get_queryset(request).filter(pk__in=ids))
                if len(rows) == len(ids) and token == _group_token(rows):
                    services.mark_not_duplicates(ids, mode=request_mode(request))
                    marked = True
        if marked:
            messages.success(request, DUPLICATES_MARKED_MESSAGE)
        else:
            messages.warning(request, DUPLICATES_STALE_MESSAGE)
        return HttpResponseRedirect(reverse("admin:finance_ledger_duplicates"))

    def delete_view(
        self,
        request: HttpRequest,
        object_id: str,
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        if request.GET.get("from") != "duplicates":
            return super().delete_view(request, object_id, extra_context)
        with transaction.atomic():
            obj = self.get_object(request, unquote(object_id))
            if obj is not None and self.has_delete_permission(request, obj):
                group = duplicates.duplicate_group_for(obj.pk, mode=request_mode(request))
                token = request.GET.get("group")
                if not group or not token or token != _group_token(group):
                    messages.warning(request, DUPLICATES_DELETE_STALE_MESSAGE)
                    return HttpResponseRedirect(reverse("admin:finance_ledger_duplicates"))
            return super().delete_view(request, object_id, extra_context)
