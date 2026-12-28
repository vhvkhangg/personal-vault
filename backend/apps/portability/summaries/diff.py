"""Pure row diffing and fingerprint tokens for AI summary previews (no Django imports)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from apps.portability.summaries.text import ParsedPart, ParsedStage
from apps.portability.summaries.works import StoredPart
from shared.work_place import RangeStyle, WorkRange, format_decimal, show_range


class RowState(StrEnum):
    CHANGE = "change"
    NEW = "new"
    SAME = "same"


STATE_LABELS: dict[RowState, str] = {
    RowState.CHANGE: "Thay",
    RowState.NEW: "Mới",
    RowState.SAME: "Giống",
}
_STATE_ORDER: dict[RowState, int] = {RowState.CHANGE: 0, RowState.NEW: 1, RowState.SAME: 2}


@dataclass(frozen=True)
class StoredArc:
    """Plain snapshot of a visible `WorkArc` row, avoiding any cross-app model import."""

    pk: UUID
    rev: UUID
    name: str
    normalized: str
    work_range: WorkRange | None
    summary: str


@dataclass(frozen=True)
class SummaryRow:
    key: str
    item_kind: str  # "summary", "ideas", "stage", "part"
    label: str
    state: RowState
    current_text: str
    incoming_text: str
    ticked: bool
    selectable: bool

    @property
    def state_label(self) -> str:
        return STATE_LABELS[self.state]


def _range_token(work_range: WorkRange | None) -> list[object] | None:
    if work_range is None:
        return None
    return [
        work_range.first.group,
        None if work_range.first.number is None else format_decimal(work_range.first.number),
        work_range.last.group,
        None if work_range.last.number is None else format_decimal(work_range.last.number),
    ]


def stage_row(
    item: ParsedStage, existing: StoredArc | None, *, style: RangeStyle
) -> tuple[SummaryRow, list[object]]:
    display_name = existing.name if existing is not None else item.name
    label = f"Giai đoạn “{display_name}”"
    if existing is None:
        state = RowState.NEW
        current_text = ""
        if item.work_range is not None:
            incoming_text = f"Khoảng: {show_range(item.work_range, style=style)}\n{item.summary}"
        else:
            incoming_text = item.summary
        touched: list[object] = ["arc", item.normalized, None]
    else:
        summary_changes = item.summary != existing.summary
        range_changes = item.work_range is not None and item.work_range != existing.work_range
        if not summary_changes and not range_changes:
            state = RowState.SAME
        else:
            replaces_existing = (summary_changes and existing.summary != "") or (
                range_changes and existing.work_range is not None
            )
            state = RowState.CHANGE if replaces_existing else RowState.NEW
        if item.work_range is not None:
            incoming_text = f"Khoảng: {show_range(item.work_range, style=style)}\n{item.summary}"
            cur_range = (
                show_range(existing.work_range, style=style)
                if existing.work_range is not None
                else ""
            )
            if cur_range and existing.summary:
                current_text = f"Khoảng: {cur_range}\n{existing.summary}"
            elif cur_range:
                current_text = f"Khoảng: {cur_range}"
            elif existing.summary:
                current_text = f"Khoảng: —\n{existing.summary}"
            else:
                current_text = ""
        else:
            current_text = existing.summary
            incoming_text = item.summary
        touched = [
            "arc",
            item.normalized,
            existing.pk.hex,
            existing.rev.hex,
            existing.summary,
            _range_token(existing.work_range),
        ]
    selectable = state is not RowState.SAME
    return (
        SummaryRow(
            key=f"arc:{item.normalized}",
            item_kind="stage",
            label=label,
            state=state,
            current_text=current_text,
            incoming_text=incoming_text,
            ticked=selectable,
            selectable=selectable,
        ),
        touched,
    )


def part_row(item: ParsedPart, existing: StoredPart | None) -> tuple[SummaryRow, list[object]]:
    if existing is None:
        state = RowState.NEW
        current_text = ""
        incoming_text = f"Tên: {item.title}\n{item.summary}" if item.title else item.summary
        touched: list[object] = ["part", item.key, None]
    else:
        summary_changes = item.summary != existing.summary
        title_changes = item.title is not None and item.title != existing.title
        if not summary_changes and not title_changes:
            state = RowState.SAME
        else:
            replaces_existing = (summary_changes and existing.summary != "") or (
                title_changes and existing.title != ""
            )
            state = RowState.CHANGE if replaces_existing else RowState.NEW
        if item.title is not None:
            incoming_text = f"Tên: {item.title}\n{item.summary}"
            if existing.title and existing.summary:
                current_text = f"Tên: {existing.title}\n{existing.summary}"
            elif existing.title:
                current_text = f"Tên: {existing.title}"
            elif existing.summary:
                current_text = f"Tên: —\n{existing.summary}"
            else:
                current_text = ""
        else:
            current_text = existing.summary
            incoming_text = item.summary
        touched = [
            "part",
            item.key,
            existing.pk.hex,
            existing.rev.hex,
            existing.title,
            existing.summary,
        ]
    selectable = state is not RowState.SAME
    return (
        SummaryRow(
            key=f"part:{item.key}",
            item_kind="part",
            label=item.label,
            state=state,
            current_text=current_text,
            incoming_text=incoming_text,
            ticked=selectable,
            selectable=selectable,
        ),
        touched,
    )


def work_text_row(
    *, key: str, label: str, existing: str, incoming: str, rev: UUID
) -> tuple[SummaryRow, list[object]]:
    if incoming == existing:
        state = RowState.SAME
    elif not existing:
        state = RowState.NEW
    else:
        state = RowState.CHANGE
    selectable = state is not RowState.SAME
    return (
        SummaryRow(
            key=key,
            item_kind=key,
            label=label,
            state=state,
            current_text=existing,
            incoming_text=incoming,
            ticked=selectable,
            selectable=selectable,
        ),
        ["work", key, rev.hex, existing],
    )


def sort_rows(rows: list[SummaryRow]) -> tuple[SummaryRow, ...]:
    """Order rows as Thay first, then Mới, then Giống, keeping file order within each state."""
    return tuple(sorted(rows, key=lambda row: _STATE_ORDER[row.state]))
