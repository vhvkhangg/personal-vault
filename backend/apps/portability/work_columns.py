"""The import columns shared by stories and films."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.portability.entry_columns import (
    FAVORITE_COLUMN,
    NAME_COLUMNS,
    NSFW_COLUMN,
    TAG_COLUMN,
    EntryValues,
    cell_text,
    check_entry_cells,
    read_int,
    read_label,
    read_yes,
    write_entry_extras,
)
from apps.portability.importers import Column, ImportContext, RowError
from apps.portability.parse import Cell
from apps.vault import selectors, services
from apps.vault.models import WORK_PROGRESS_MAX_LENGTH, ReleaseStatus
from shared.privacy import PrivacyMode

WORK_DETAILS = (
    Column("Quốc gia", False, False, "Tên tiếng Việt, tiếng Anh hoặc mã", "Trung Quốc"),
    Column("Ngôn ngữ gốc", False, False, "Tên tiếng Việt, tiếng Anh hoặc mã", "zh"),
    Column("Năm", False, False, "Số nguyên từ 1000 đến 2100", "2015"),
    Column(
        "Phát hành", False, False, "Sắp ra, Đang ra, Hoàn thành, Tạm ngưng, Ngừng hẳn", "Hoàn thành"
    ),
    Column("Trạng thái", False, False, "Muốn đọc, Đang đọc, Đã đọc, Tạm dừng, Bỏ dở", "Đã đọc"),
    Column("Tiến độ", False, False, "Chữ, tối đa 50 ký tự", "Extra 2"),
)
WORK_EXTRAS = (
    TAG_COLUMN,
    Column("Điểm", False, False, "Số nguyên từ 1 đến 10", "9"),
    FAVORITE_COLUMN,
    NSFW_COLUMN,
    Column("Nhận xét", False, False, "Chữ, giữ xuống dòng", "Rất hay."),
)


def work_columns(
    *, formats: tuple[Column, ...], details: tuple[Column, ...], status: Column
) -> tuple[Column, ...]:
    return (
        *NAME_COLUMNS,
        *formats,
        *(status if column.heading == status.heading else column for column in WORK_DETAILS),
        *details,
        *WORK_EXTRAS,
    )


@dataclass(frozen=True)
class WorkValues:
    entry: EntryValues
    nsfw: bool
    work: services.WorkData
    rating: int | None


def _ref(
    cells: Mapping[str, Cell],
    column: str,
    kind: selectors.ReferenceList,
    errors: list[RowError],
    *,
    mode: PrivacyMode,
    context: ImportContext,
) -> UUID | None:
    text = cell_text(cells, column)
    if not text:
        return None
    found = selectors.find_reference(kind, text, mode=mode, cache=context.references)
    if found is None:
        errors.append(RowError(column, f"{column}: không tìm thấy “{text}” trong danh sách."))
        return None
    return found.pk


def check_work_cells(
    cells: Mapping[str, Cell],
    *,
    mode: PrivacyMode,
    status_labels: Mapping[str, str],
    context: ImportContext,
) -> tuple[WorkValues, list[RowError]]:
    entry, errors = check_entry_cells(cells, mode=mode, context=context)
    nsfw = read_yes(cells, "NSFW", errors)
    progress = cell_text(cells, "Tiến độ")
    if len(progress) > WORK_PROGRESS_MAX_LENGTH:
        errors.append(RowError("Tiến độ", f"Tiến độ: tối đa {WORK_PROGRESS_MAX_LENGTH} ký tự."))
    work = services.WorkData(
        country_id=_ref(
            cells,
            "Quốc gia",
            selectors.ReferenceList.COUNTRY,
            errors,
            mode=mode,
            context=context,
        ),
        original_language_id=_ref(
            cells,
            "Ngôn ngữ gốc",
            selectors.ReferenceList.LANGUAGE,
            errors,
            mode=mode,
            context=context,
        ),
        year=read_int(cells, "Năm", errors, low=1000, high=2100),
        release_status=read_label(cells, "Phát hành", dict(ReleaseStatus.choices), errors),
        status=read_label(cells, "Trạng thái", status_labels, errors),
        progress=progress,
        review=cell_text(cells, "Nhận xét"),
    )
    rating = read_int(cells, "Điểm", errors, low=1, high=10)
    return WorkValues(entry, nsfw, work, rating), errors


def write_work_extras(
    entry_id: UUID, values: WorkValues, *, mode: PrivacyMode, now: datetime
) -> None:
    write_entry_extras(entry_id, values.entry, mode=mode, now=now)
    if values.rating is not None:
        services.set_rating(entry_id, mode=mode, rating=values.rating, now=now)
