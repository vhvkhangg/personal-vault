"""The import columns shared by stories and films."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.portability.importers import Column, ImportContext, RowError
from apps.portability.parse import Cell, match_label, parse_int, parse_yes_no, split_several
from apps.vault import selectors, services
from apps.vault.models import NAME_MAX_LENGTH, WORK_PROGRESS_MAX_LENGTH, NameLanguage, ReleaseStatus
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import has_letter_or_digit, normalize_name

NAME_COLUMNS = (
    Column("Tên", True, False, "Tên chính", "Kiếm Mộng Giang Hồ"),
    Column("Tên khác", False, True, "Các tên cách nhau bằng dấu ;", "剑梦江湖; Sword Dream"),
)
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
YES_NO = "Có: ✓, ★, x, có, 1, true. Không: để trống, không, 0, false."
WORK_EXTRAS = (
    Column(
        "Tag",
        False,
        True,
        "Cách nhau bằng ; hoặc ,; ghi “Nhóm: Tag” khi trùng tên",
        "Cổ Trang; Kết thúc: HE",
    ),
    Column("Điểm", False, False, "Số nguyên từ 1 đến 10", "9"),
    Column("Yêu thích", False, False, YES_NO, "✓"),
    Column("NSFW", False, False, YES_NO, "✓"),
    Column("Riêng tư", False, False, YES_NO, "✓"),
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
    names: list[str]
    work: services.WorkData
    tags: list[UUID]
    rating: int | None
    favorite: bool
    nsfw: bool
    sensitivity_override: Sensitivity | None

    def new_names(self) -> list[services.NewName]:
        return [services.NewName(name, NameLanguage.OTHER) for name in self.names]


def cell_text(cells: Mapping[str, Cell], column: str) -> str:
    value = cells.get(column)
    return value.strip() if isinstance(value, str) else ""


def read_label(
    cells: Mapping[str, Cell], column: str, labels: Mapping[str, str], errors: list[RowError]
) -> str | None:
    text = cell_text(cells, column)
    if not text:
        return None
    value = match_label(text, labels)
    if value is None:
        errors.append(
            RowError(
                column,
                f"{column}: “{text}” không có trong danh sách: {', '.join(labels.values())}.",
            )
        )
    return value


def read_int(
    cells: Mapping[str, Cell],
    column: str,
    errors: list[RowError],
    *,
    low: int,
    high: int | None = None,
) -> int | None:
    text = cell_text(cells, column)
    if not text:
        return None
    value = parse_int(text, low=low, high=high)
    if value is None:
        bounds = f"từ {low} trở lên" if high is None else f"từ {low} đến {high}"
        errors.append(RowError(column, f"{column}: cần là số nguyên {bounds} (đang là “{text}”)."))
    return value


def valid_name(text: str) -> bool:
    return len(text) <= NAME_MAX_LENGTH and has_letter_or_digit(normalize_name(text))


def name_error(column: str) -> RowError:
    return RowError(column, f"{column}: tên cần có chữ hoặc số, tối đa 500 ký tự.")


def _names(cells: Mapping[str, Cell], errors: list[RowError]) -> list[str]:
    primary = cell_text(cells, "Tên")
    if not primary:
        errors.append(RowError("Tên", "Tên: không được để trống."))
    valid: list[str] = []
    seen: set[str] = set()
    for column, names in (
        ("Tên", [primary] if primary else []),
        ("Tên khác", split_several(cells.get("Tên khác"), ";")),
    ):
        for name in names:
            key = normalize_name(name)
            if not valid_name(name):
                error = name_error(column)
                if error not in errors:
                    errors.append(error)
            elif key in seen:
                errors.append(
                    RowError(column, f"{column}: {services.DuplicateName.public_message}")
                )
            else:
                seen.add(key)
                valid.append(name)
    return valid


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


def _yes(cells: Mapping[str, Cell], column: str, errors: list[RowError]) -> bool:
    text = cell_text(cells, column)
    answer = parse_yes_no(text)
    if answer is None:
        errors.append(
            RowError(
                column,
                f"{column}: ghi ✓ nếu có, để trống nếu không (đang là “{text}”).",
            )
        )
    return answer is True


def _tags(cells: Mapping[str, Cell], errors: list[RowError], *, mode: PrivacyMode) -> list[UUID]:
    ids: dict[UUID, None] = {}
    picked_groups: set[UUID] = set()
    for token in split_several(cells.get("Tag"), ";,"):
        group, sep, raw_name = token.partition(":")
        group, name = group.strip(), raw_name.strip() if sep else token
        matches = selectors.find_tags(name, mode=mode)
        if sep:
            key = normalize_name(group)
            matches = [tag for tag in matches if tag.group.normalized == key]
            if not matches and all(
                normalize_name(row.name) != key for row in selectors.list_tag_groups(mode=mode)
            ):
                errors.append(RowError("Tag", f"Tag: không có nhóm “{group}”."))
                continue
        if not matches:
            errors.append(
                RowError(
                    "Tag",
                    f"Tag: “{name}” chưa có. Tạo tag trong admin (Tag, chọn nhóm) "
                    "rồi tải file lên lại.",
                )
            )
        elif len(matches) > 1:
            groups = ", ".join(tag.group.name for tag in matches)
            errors.append(
                RowError(
                    "Tag",
                    f"Tag: “{name}” có ở nhiều nhóm ({groups}); ghi “Nhóm: {name}”.",
                )
            )
        else:
            tag = matches[0]
            if tag.pk in ids:
                continue
            if tag.group.single_choice and tag.group_id in picked_groups:
                errors.append(RowError("Tag", f"Tag: nhóm “{tag.group.name}” chỉ chọn một tag."))
            ids[tag.pk] = None
            picked_groups.add(tag.group_id)
    return list(ids)


def check_work_cells(
    cells: Mapping[str, Cell],
    *,
    mode: PrivacyMode,
    status_labels: Mapping[str, str],
    context: ImportContext,
) -> tuple[WorkValues, list[RowError]]:
    errors: list[RowError] = []
    names = _names(cells, errors)
    if earlier := next(
        (
            context.names_seen[key]
            for name in names
            if (key := normalize_name(name)) in context.names_seen
        ),
        None,
    ):
        errors.append(RowError("Tên", f"Tên: trùng với {earlier}."))
    progress = cell_text(cells, "Tiến độ")
    if len(progress) > WORK_PROGRESS_MAX_LENGTH:
        errors.append(RowError("Tiến độ", "Tiến độ: tối đa 50 ký tự."))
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
    return WorkValues(
        names,
        work,
        _tags(cells, errors, mode=mode),
        read_int(cells, "Điểm", errors, low=1, high=10),
        _yes(cells, "Yêu thích", errors),
        _yes(cells, "NSFW", errors),
        Sensitivity.PRIVATE if _yes(cells, "Riêng tư", errors) else None,
    ), errors


def write_work_extras(
    entry_id: UUID, values: WorkValues, *, mode: PrivacyMode, now: datetime
) -> None:
    if values.tags:
        services.set_entry_tags(entry_id, mode=mode, tag_ids=values.tags, now=now)
    if values.rating is not None:
        services.set_rating(entry_id, mode=mode, rating=values.rating, now=now)
    if values.favorite:
        services.set_favorite(entry_id, mode=mode, favorite=True, now=now)
