"""Import fields shared by works, notes and places."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.portability.importers import Column, ImportContext, RowError
from apps.portability.parse import Cell, match_label, parse_int, parse_yes_no, split_several
from apps.vault import selectors, services
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage
from shared.privacy import PrivacyMode
from shared.text import has_letter_or_digit, normalize_name

NAME_COLUMNS = (
    Column("Tên", True, False, "Tên chính", "Kiếm Mộng Giang Hồ", aliases=("title",)),
    Column(
        "Tên khác",
        False,
        True,
        "Các tên cách nhau bằng dấu ;",
        "剑梦江湖; Sword Dream",
        aliases=("aliases",),
    ),
)
TAG_COLUMN = Column(
    "Tag",
    False,
    True,
    "Cách nhau bằng ; hoặc ,; ghi “Nhóm: Tag” khi trùng tên",
    "Cổ Trang; Kết thúc: HE",
    aliases=("tags",),
)
YES_NO = "Có: ✓, ★, x, có, 1, true. Không: để trống, không, 0, false."
FAVORITE_COLUMN = Column("Yêu thích", False, False, YES_NO, "✓")
NSFW_COLUMN = Column("NSFW", False, False, YES_NO, "✓")  # only for kinds that can be NSFW


@dataclass(frozen=True)
class EntryValues:
    names: list[str]
    tags: list[UUID]
    favorite: bool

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


def read_reference(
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


def valid_name(text: str) -> bool:
    return len(text) <= NAME_MAX_LENGTH and has_letter_or_digit(normalize_name(text))


def name_error(column: str) -> RowError:
    return RowError(column, f"{column}: tên cần có chữ hoặc số, tối đa {NAME_MAX_LENGTH} ký tự.")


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


def read_yes(cells: Mapping[str, Cell], column: str, errors: list[RowError]) -> bool:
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


def check_entry_cells(
    cells: Mapping[str, Cell], *, mode: PrivacyMode, context: ImportContext
) -> tuple[EntryValues, list[RowError]]:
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
    return EntryValues(
        names,
        _tags(cells, errors, mode=mode),
        read_yes(cells, "Yêu thích", errors),
    ), errors


def write_entry_extras(
    entry_id: UUID, values: EntryValues, *, mode: PrivacyMode, now: datetime
) -> None:
    if values.tags:
        services.set_entry_tags(entry_id, mode=mode, tag_ids=values.tags, now=now)
    if values.favorite:
        services.set_favorite(entry_id, mode=mode, favorite=True, now=now)
