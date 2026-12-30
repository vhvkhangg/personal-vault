"""What the admin page "Kiểm tra ảnh" says (docs/modules/small-gaps.md → 4. Pictures)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.urls import reverse

from apps.media import services
from apps.media.admin_trash import entry_label
from apps.media.services import CheckState, Line, Look, Progress, RunState
from apps.vault.admin_kit import api_address
from shared.privacy import PrivacyMode
from shared.text import counted_number

TO_DRIVE = "“Sửa” chép lại lên Google Drive"
TO_HERE = "“Sửa” tải lại về máy này"
IN_TRASH = "(trong thùng rác)"


@dataclass(frozen=True)
class StateText:
    counted: str  # after "1 ảnh"
    state: str
    todo: str


# In the order of the page: worst first.
STATE_TEXTS = {
    CheckState.NO_GOOD_COPY: StateText(
        "không có bản nào tốt ở máy này và Google Drive",
        "Không có bản nào tốt ở máy này và Google Drive",
        "Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. Không còn ở đâu nữa thì xóa ảnh này, "
        "xóa hẳn nó trong Thùng rác, rồi thêm lại.",
    ),
    CheckState.MISSING_ON_DRIVE: StateText(
        "thiếu trên Google Drive, máy này còn giữ",
        "Thiếu trên Google Drive, máy này còn giữ",
        TO_DRIVE,
    ),
    CheckState.DAMAGED_ON_DRIVE: StateText(
        "hỏng trên Google Drive, máy này còn giữ",
        "Hỏng trên Google Drive, máy này còn giữ",
        TO_DRIVE,
    ),
    CheckState.DAMAGED_HERE: StateText(
        "hỏng trên máy này, Google Drive còn",
        "Hỏng trên máy này, Google Drive còn",
        TO_HERE,
    ),
    CheckState.MISSING_HERE: StateText(
        "chưa có trên máy này, Google Drive còn",
        "Chưa có trên máy này, Google Drive còn",
        TO_HERE,
    ),
    CheckState.STILL_COMING: StateText(
        "mới, có thể Google Drive chưa tải xong",
        "Ảnh mới, có thể Google Drive chưa tải xong.",
        "Chờ một lát rồi mở lại trang này.",
    ),
}
# What to do about a picture without a good copy that is in the trash already.
LOST_IN_TRASH = (
    "Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. "
    "Không còn ở đâu nữa thì xóa hẳn ảnh này trong Thùng rác rồi thêm lại."
)
# Google Drive was not looked at, so nothing is said of it.
HERE_ONLY_TEXTS = {
    CheckState.DAMAGED_HERE: StateText("hỏng trên máy này", "Hỏng trên máy này", ""),
    CheckState.MISSING_HERE: StateText("chưa có trên máy này", "Chưa có trên máy này", ""),
}
WORK_LABELS = {RunState.CHECKING: "Đang kiểm tra", RunState.REPAIRING: "Đang sửa"}


def _summary(look: Look, texts: dict[CheckState, StateText]) -> str:
    if not look.pictures:
        return "Chưa có ảnh nào."
    pictures = f"{counted_number(look.pictures)} ảnh"
    if not look.lines:
        if not look.drive_seen:
            return f"{pictures}, đã giữ đủ trên máy này."
        if look.problem:  # no key to open a file with, so not every one was looked at
            return f"{pictures}."
        return f"{pictures}, không thấy ảnh nào thiếu hay hỏng."
    counts = ((look.count(state), text.counted) for state, text in texts.items())
    found = (f"{counted_number(count)} ảnh {counted}." for count, counted in counts if count)
    return " ".join((f"{pictures}.", *found))


def _row(line: Line, texts: dict[CheckState, StateText]) -> dict[str, str]:
    text = texts[line.state]
    is_lost_in_trash = line.in_trash and line.state is CheckState.NO_GOOD_COPY
    return {
        "name": entry_label(line.row),
        # One in the trash has no page of its own.
        "url": "" if line.in_trash else reverse("admin:media_media_change", args=[line.row.pk]),
        "in_trash": IN_TRASH if line.in_trash else "",
        "file": "Ảnh nhỏ" if line.small else "Ảnh gốc",
        "state": text.state,
        "todo": LOST_IN_TRASH if is_lost_in_trash else text.todo,
    }


def _work_text(progress: Progress) -> str:
    label = WORK_LABELS.get(progress.state)
    if label is None:
        return ""
    if progress.checked is None or progress.total is None:
        return f"{label}…"
    done, total = counted_number(progress.checked), counted_number(progress.total)
    return f"{label}: {done} trên {total} ảnh."


def page_context(*, mode: PrivacyMode) -> dict[str, Any]:
    # The progress first: work that ends meanwhile is told by the next question of the page. The
    # other way round, "xong" would stand beside the lines from before, and it asks no more.
    progress = services.check_progress(mode=mode)
    look = services.quick_look(mode=mode)
    texts = STATE_TEXTS if look.drive_seen else HERE_ONLY_TEXTS
    shown = look.lines[: services.MAX_LINES]
    more = len(look.lines) - len(shown)
    work = _work_text(progress)
    return {
        "problem": look.problem,
        "work": work,
        "work_label": WORK_LABELS.get(progress.state, ""),
        "work_state": progress.state.value,
        "check_address": api_address("media_check", mode=mode),
        "message": progress.message,
        "summary": _summary(look, texts),
        "rows": [_row(line, texts) for line in shown],
        "more": f"Còn {counted_number(more)} dòng nữa." if more else "",
        "can_mend": look.can_mend,
    }
