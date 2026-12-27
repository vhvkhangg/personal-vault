"""Validate and write one imported film at a time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.film.models import STATUS_LABELS, Film, FilmFormat, FilmStyle
from apps.film.services import create_film
from apps.people.imports import CreditValue, check_credits, write_credits
from apps.portability.entry_columns import cell_text, read_label
from apps.portability.importers import CheckedRow, Column, ImportContext, Importer, RowError
from apps.portability.markdown import after_text
from apps.portability.parse import Cell
from apps.portability.work_columns import (
    WorkValues,
    check_work_cells,
    work_columns,
    write_work_extras,
)
from apps.vault.selectors import find_live_entries
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class FilmValues:
    common: WorkValues
    format: FilmFormat
    style: FilmStyle
    source: UUID | None
    credits: list[CreditValue]


def _source(cells: Mapping[str, Cell], errors: list[RowError], *, mode: PrivacyMode) -> UUID | None:
    column = "Chuyển thể từ"
    name = cell_text(cells, column)
    if not name:
        return None
    matches = find_live_entries(name, kind="fiction.fiction", mode=mode)
    if len(matches) == 1:
        return matches[0].pk
    if matches:
        message = f"{column}: có {len(matches)} truyện tên “{name}”. Để trống rồi gắn sau khi nhập."
    else:
        message = f"{column}: không có truyện tên “{name}”."
    errors.append(RowError(column, message))
    return None


def check(cells: Mapping[str, Cell], *, mode: PrivacyMode, context: ImportContext) -> CheckedRow:
    common, errors = check_work_cells(
        cells,
        mode=mode,
        status_labels=STATUS_LABELS,
        runs_heading="Lần xem",
        context=context,
    )
    format_value = read_label(cells, "Định dạng", dict(FilmFormat.choices), errors)
    style = read_label(cells, "Hình thức", dict(FilmStyle.choices), errors)
    credits = check_credits(
        cells,
        {"Đạo diễn": "director", "Diễn viên": "actor", "Người tham gia khác": None},
        kind=Film.entry_kind(),
        mode=mode,
        context=context,
        errors=errors,
    )
    source = _source(cells, errors, mode=mode)
    values = FilmValues(
        common,
        FilmFormat(format_value or FilmFormat.OTHER),
        FilmStyle(style or FilmStyle.OTHER),
        source,
        credits,
    )
    references = (*((source,) if source is not None else ()), *common.entry.tags)
    return CheckedRow(values, errors, common.entry.names, references)


def write(values: object, *, mode: PrivacyMode, now: datetime, context: ImportContext) -> UUID:
    if not isinstance(values, FilmValues):
        raise TypeError("expected validated film values")
    common = values.common
    film = create_film(
        mode=mode,
        now=now,
        names=common.entry.new_names(),
        format=values.format,
        style=values.style,
        adapted_from=values.source,
        work=common.work,
        nsfw=common.nsfw,
    )
    write_work_extras(film.pk, common, mode=mode, now=now)
    write_credits(film.pk, values.credits, mode=mode, now=now, context=context)
    return film.pk


IMPORTER = Importer(
    module="film",
    title="Phim",
    noun="phim",
    kind=Film.entry_kind(),
    columns=work_columns(
        formats=(
            Column(
                "Định dạng", False, False, "Phim lẻ, Phim bộ, Khác; để trống là Khác", "Phim lẻ"
            ),
            Column(
                "Hình thức",
                False,
                False,
                "Người đóng, Hoạt hình, Khác; để trống là Khác",
                "Hoạt hình",
            ),
        ),
        status=Column("Trạng thái", False, False, ", ".join(STATUS_LABELS.values()), "Đã xem"),
        runs=Column(
            "Lần xem",
            False,
            True,
            "Các lần đã xem, cách nhau bằng ;, mỗi lần ghi ngày kết thúc hoặc bắt đầu → kết thúc",
            "2019; 03/2024 → 05/2024",
        ),
        details=(
            Column("Đạo diễn", False, True, "Các tên cách nhau bằng dấu ;", "Trần Minh"),
            Column(
                "Diễn viên",
                False,
                True,
                "Ghi “Tên” hoặc “Tên (vai Nhân vật)”; cách nhau bằng ;",
                "Lê Hà (vai Tiểu Vân)",
            ),
            Column(
                "Người tham gia khác",
                False,
                True,
                "Ghi “Tên (Biên kịch)” hoặc “Tên (Khác)”; cách nhau bằng ;",
                "Đỗ An (Biên kịch)",
            ),
            Column("Chuyển thể từ", False, False, "Tên một truyện đã có", "Kiếm Mộng Giang Hồ"),
        ),
    ),
    long_text="Nhận xét",
    keep_unknown=after_text,
    check=check,
    write=write,
)
