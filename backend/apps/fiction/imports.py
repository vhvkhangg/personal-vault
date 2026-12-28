"""Validate and write one imported story at a time."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.fiction.models import (
    CHAPTERS_MAX,
    STATUS_LABELS,
    Fiction,
    FictionFormat,
)
from apps.fiction.services import create_fiction
from apps.people.imports import CreditValue, check_credits, write_credits
from apps.portability.entry_columns import cell_text, read_int, read_label
from apps.portability.importers import CheckedRow, Column, ImportContext, Importer, RowError
from apps.portability.markdown import after_text
from apps.portability.parse import Cell, split_several
from apps.portability.work_columns import (
    WorkValues,
    check_work_cells,
    work_columns,
    write_work_extras,
)
from apps.vault import services as vault
from apps.vault.models import ProgressStatus
from shared.privacy import PrivacyMode
from shared.work_place import Place, read_place

_RUN_ARROW_RE = re.compile(r"→|->")


@dataclass(frozen=True)
class FictionValues:
    common: WorkValues
    format: FictionFormat
    chapters: int | None
    progress: Place | None
    runs: tuple[vault.RunData, ...]
    credits: list[CreditValue]


def _unreadable_run(column: str, item: str) -> RowError:
    return RowError(
        column,
        f"{column}: không đọc được “{item}”. "
        "Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay.",
    )


def _runs(cells: Mapping[str, Cell], errors: list[RowError]) -> tuple[vault.RunData, ...]:
    column = "Lần đọc"
    runs: list[vault.RunData] = []
    now = vault.clock.now()
    for item in split_several(cells.get(column), ";"):
        parts = _RUN_ARROW_RE.split(item)
        if len(parts) == 1:
            started, ended = "", item
        elif len(parts) == 2:
            started, ended = parts[0].strip(), parts[1].strip()
        else:
            started, ended = "", ""
        if not started and not ended:
            errors.append(_unreadable_run(column, item))
            continue
        try:
            checked = vault.check_run(
                vault.RunData(ProgressStatus.DONE, started_on=started, ended_on=ended),
                now=now,
            )
        except vault.RunDatesReversed:
            errors.append(
                RowError(column, f"{column}: “{item}” có ngày bắt đầu sau ngày kết thúc.")
            )
        except vault.InvalidRun:
            errors.append(_unreadable_run(column, item))
        else:
            runs.append(checked)
    return tuple(runs)


def check(cells: Mapping[str, Cell], *, mode: PrivacyMode, context: ImportContext) -> CheckedRow:
    common, errors = check_work_cells(
        cells,
        mode=mode,
        status_labels=STATUS_LABELS,
        context=context,
    )
    format_value = read_label(cells, "Định dạng", dict(FictionFormat.choices), errors)
    progress_text = cell_text(cells, "Tiến độ")
    progress: Place | None = None
    if progress_text:
        try:
            progress = read_place(progress_text)
        except ValueError:
            errors.append(
                RowError(
                    "Tiến độ",
                    "Tiến độ: ghi như 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2 "
                    f"(đang là “{progress_text}”).",
                )
            )
    runs = _runs(cells, errors)
    chapters = read_int(cells, "Số chương", errors, low=0, high=CHAPTERS_MAX)
    credits = check_credits(
        cells,
        {"Tác giả": "author"},
        kind=Fiction.entry_kind(),
        mode=mode,
        context=context,
        errors=errors,
    )
    values = FictionValues(
        common,
        FictionFormat(format_value or FictionFormat.OTHER),
        chapters,
        progress,
        runs,
        credits,
    )
    return CheckedRow(values, errors, common.entry.names, tuple(common.entry.tags))


def write(values: object, *, mode: PrivacyMode, now: datetime, context: ImportContext) -> UUID:
    if not isinstance(values, FictionValues):
        raise TypeError("expected validated story values")
    common = values.common
    story = create_fiction(
        mode=mode,
        now=now,
        names=common.entry.new_names(),
        format=values.format,
        chapter_count=values.chapters,
        progress=values.progress,
        work=common.work,
        nsfw=common.nsfw,
    )
    write_work_extras(story.pk, common, mode=mode, now=now)
    for run in values.runs:
        vault.add_run(story.pk, mode=mode, now=now, run=run)
    write_credits(story.pk, values.credits, mode=mode, now=now, context=context)
    return story.pk


IMPORTER = Importer(
    module="fiction",
    title="Truyện",
    noun="truyện",
    kind=Fiction.entry_kind(),
    columns=work_columns(
        formats=(
            Column(
                "Định dạng",
                False,
                False,
                "Truyện chữ, Truyện tranh, Khác; để trống là Khác",
                "Truyện chữ",
            ),
        ),
        status=Column("Trạng thái", False, False, ", ".join(STATUS_LABELS.values()), "Đã đọc"),
        details=(
            Column(
                "Tiến độ",
                False,
                False,
                "Ví dụ: 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2",
                "Extra 2",
            ),
            Column(
                "Lần đọc",
                False,
                True,
                "Các lần đã đọc, cách nhau bằng ;, mỗi lần ghi ngày kết thúc "
                "hoặc bắt đầu → kết thúc",
                "2019; 03/2024 → 05/2024",
            ),
            Column("Số chương", False, False, "Số nguyên từ 0 đến 20.000", "1200"),
            Column(
                "Tác giả",
                False,
                True,
                "Cách nhau bằng ;, vai khác ghi “Tên (vai trò)”",
                "Lâm Vân; Mộc Lan (Họa sĩ)",
            ),
        ),
    ),
    long_text="Nhận xét",
    keep_unknown=after_text,
    check=check,
    write=write,
)
