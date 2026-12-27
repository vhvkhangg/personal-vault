"""Validate and write one imported story at a time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.fiction.models import CHAPTERS_MAX, STATUS_LABELS, Fiction, FictionFormat
from apps.fiction.services import create_fiction
from apps.people.imports import CreditValue, check_credits, write_credits
from apps.portability.entry_columns import cell_text, read_int, read_label
from apps.portability.importers import CheckedRow, Column, ImportContext, Importer, RowError
from apps.portability.markdown import after_text
from apps.portability.parse import Cell
from apps.portability.work_columns import (
    WorkValues,
    check_work_cells,
    work_columns,
    write_work_extras,
)
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class FictionValues:
    common: WorkValues
    format: FictionFormat
    chapters: int | None
    credits: list[CreditValue]


def check(cells: Mapping[str, Cell], *, mode: PrivacyMode, context: ImportContext) -> CheckedRow:
    common, errors = check_work_cells(
        cells,
        mode=mode,
        status_labels=STATUS_LABELS,
        runs_heading="Lần đọc",
        context=context,
    )
    format_value = read_label(cells, "Định dạng", dict(FictionFormat.choices), errors)
    chapters = read_int(cells, "Số chương", errors, low=0)
    if chapters is not None and chapters > CHAPTERS_MAX:
        text = cell_text(cells, "Số chương")
        errors.append(
            RowError(
                "Số chương",
                f"Số chương: cần là số nguyên từ 0 đến {CHAPTERS_MAX} (đang là “{text}”).",
            )
        )
    credits = check_credits(
        cells,
        {"Tác giả": "author"},
        kind=Fiction.entry_kind(),
        mode=mode,
        context=context,
        errors=errors,
    )
    values = FictionValues(
        common, FictionFormat(format_value or FictionFormat.OTHER), chapters, credits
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
        work=common.work,
        nsfw=common.nsfw,
    )
    write_work_extras(story.pk, common, mode=mode, now=now)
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
        runs=Column(
            "Lần đọc",
            False,
            True,
            "Các lần đã đọc, cách nhau bằng ;, mỗi lần ghi ngày kết thúc hoặc bắt đầu → kết thúc",
            "2019; 03/2024 → 05/2024",
        ),
        details=(
            Column("Số chương", False, False, "Số nguyên từ 0 trở lên", "1200"),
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
