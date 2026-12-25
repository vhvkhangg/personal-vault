"""The one-line sync and backup status tag (docs/modules/sync.md → One status line (S10))."""

from __future__ import annotations

from dataclasses import dataclass
from typing import assert_never
from urllib.parse import urlencode

from django import template
from django.urls import reverse

from apps.sync.selectors import FolderState
from apps.sync.status_line import LineAction, LineKind, status_line
from apps.vault import services as vault
from shared.privacy import request_mode

register = template.Library()


@dataclass(frozen=True)
class _Button:
    label: str
    url: str
    is_post: bool = False


def _css_class(kind: LineKind) -> str:
    match kind:
        case LineKind.TODO:
            return "warning"
        case LineKind.WAIT:
            return "info"
        case LineKind.FINE:
            return "success"
        case _ as unreachable:
            assert_never(unreachable)


def _open_conflicts_url() -> str:
    return f"{reverse('admin:sync_conflict_changelist')}?closed_at__isempty=1"


def _button(action: LineAction | None, *, on_sync_page: bool) -> _Button | None:
    if action is None:
        return None
    if on_sync_page and action in (LineAction.TURN_ON, LineAction.SYNC_PAGE):
        return None
    match action:
        case LineAction.TURN_ON:
            return _Button("Bật đồng bộ", reverse("admin:sync_machine_changelist"))
        case LineAction.CHOOSE_FOLDER:
            return _Button("Chọn thư mục", reverse("admin:sync_folder"))
        case LineAction.SYNC:
            return _Button("Đồng bộ ngay", reverse("admin:sync_sync_now"), is_post=True)
        case LineAction.SYNC_PAGE:
            return _Button("Mở trang Đồng bộ", reverse("admin:sync_machine_changelist"))
        case LineAction.CONFLICTS:
            return _Button("Xem xung đột", _open_conflicts_url())
        case LineAction.PIN:
            query = urlencode({"next": _open_conflicts_url()})
            return _Button("Mở NSFW", f"{reverse('privacy-unlock')}?{query}")
        case _ as unreachable:
            assert_never(unreachable)


@register.inclusion_tag("sync/_status_line.html", takes_context=True)
def sync_line(
    context: template.Context,
    folder_state: FolderState | None = None,
    on_sync_page: bool = False,
) -> dict[str, object]:
    mode = request_mode(context["request"])
    line = status_line(mode=mode, now=vault.clock.now(), folder_state=folder_state)
    return {
        "css_class": _css_class(line.kind),
        "text": line.text,
        "button": _button(line.action, on_sync_page=on_sync_page),
    }
