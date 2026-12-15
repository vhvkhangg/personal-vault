"""The export read (docs/modules/portability.md → Use cases). Rows come from each
module's exporter, which reads through its selectors with the mode chosen here."""

from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from hashlib import sha256
from uuid import UUID

from django.utils import timezone

from apps.portability.exporters import EXPORTERS, Exporter
from apps.portability.importers import IMPORTERS, CheckedRow, ImportContext, Importer, RowError
from apps.portability.parse import Cell, FileError, FileKind, RawRow, heading_key, read_file
from apps.portability.render import markdown_file
from apps.vault import selectors as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode
from shared.text import normalize_name

logger = logging.getLogger(__name__)

PRIVATE_COLUMN = "Riêng tư"
PRIVATE_MARK = "✓"


class IncludePrivateNeedsPrivateMode(VaultError):
    """Private entries are exported only from PRIVATE mode."""

    public_message = "Mở khóa chế độ riêng tư (PIN) để xuất cả mục riêng tư."


class CrossSiteExportRefused(VaultError):
    """Another site may not make the browser download PRIVATE entries (they would land
    in the download folder in plain text)."""

    public_message = "Mở trang xuất từ chính app này để xuất cả mục riêng tư."


# `Sec-Fetch-Site` values of a request the owner started here: a link in the app, or the
# address typed in the browser. Browsers without the header are treated as same-site.
OWN_REQUEST_SITES = frozenset({"same-origin", "none"})


@dataclass(frozen=True)
class ExportFile:
    file_name: str
    text: str


def list_exports(*, mode: PrivacyMode) -> list[Exporter]:
    """Every module that can be exported. The list is the same in both modes; `mode`
    stays because every selector takes it (an architecture test)."""
    return EXPORTERS.all()


def export_module(
    module: str,
    *,
    mode: PrivacyMode,
    include_private: bool,
    now: datetime,
    fetch_site: str | None,  # no default: every caller says where the request came from
) -> ExportFile:
    """The module's file: PUBLIC entries only, unless `include_private` in PRIVATE mode
    and the request came from this app (`fetch_site`, the `Sec-Fetch-Site` header)."""
    exporter = EXPORTERS.get(module)
    if include_private and mode is not PrivacyMode.PRIVATE:
        raise IncludePrivateNeedsPrivateMode
    if include_private and fetch_site is not None and fetch_site not in OWN_REQUEST_SITES:
        raise CrossSiteExportRefused
    export_mode = PrivacyMode.PRIVATE if include_private else PrivacyMode.PUBLIC
    rows = list(exporter.rows(mode=export_mode))
    if exporter.sort_key is not None:
        rows.sort(key=exporter.sort_key)
    columns, cells = exporter.columns, [row.cells for row in rows]
    if include_private:
        columns = (*columns, PRIVATE_COLUMN)
        cells = [(*row.cells, PRIVATE_MARK if row.private else "") for row in rows]
    scope = "gồm cả mục riêng tư" if include_private else "chỉ mục công khai"
    stamp = timezone.localtime(now).strftime("%Y-%m-%d %H:%M")
    summary = f"Xuất lúc {stamp} (giờ Việt Nam) · {len(rows)} mục · {scope}"
    logger.info("export module=%s include_private=%s", module, include_private)
    suffix = "-all" if include_private else ""
    return ExportFile(
        file_name=f"{module}{suffix}.md",
        text=markdown_file(title=exporter.title, summary=summary, columns=columns, rows=cells),
    )


class ImportNeedsPrivateMode(VaultError):
    public_message = "Mở khóa chế độ riêng tư (PIN) để nhập dữ liệu."


class RowStatus(StrEnum):
    NEW = "new"
    EXISTS = "exists"
    SIMILAR = "similar"
    ERROR = "error"


STATUS_LABELS = {
    RowStatus.NEW: "Mới",
    RowStatus.EXISTS: "Đã có",
    RowStatus.SIMILAR: "Có thể trùng",
    RowStatus.ERROR: "Lỗi",
}


def _row_label(file_kind: FileKind) -> str:
    return "Dòng" if file_kind is FileKind.CSV else "Mục"


@dataclass(frozen=True)
class PreviewRow:
    number: int
    label: str
    name: str
    status: RowStatus
    ticked: bool
    matches: list[vault.NameMatch]
    errors: list[RowError]

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]


@dataclass(frozen=True)
class Preview:
    rows: list[PreviewRow]
    fingerprint: str
    file_kind: FileKind
    checked: list[CheckedRow] = field(repr=False)
    people: dict[str, UUID | None] = field(repr=False)

    @property
    def summary(self) -> str:
        counts = Counter(row.status for row in self.rows)
        return (
            f"{counts[RowStatus.NEW]} dòng mới · {counts[RowStatus.EXISTS]} đã có · "
            f"{counts[RowStatus.SIMILAR]} có thể trùng · {counts[RowStatus.ERROR]} lỗi."
        )

    @property
    def error_count(self) -> int:
        return sum(len(row.errors) for row in self.rows)

    @property
    def first_column(self) -> str:
        return _row_label(self.file_kind)

    def with_error(self, number: int, error: RowError) -> Preview:
        rows = [
            replace(row, status=RowStatus.ERROR, ticked=False, errors=[*row.errors, error])
            if row.number == number
            else row
            for row in self.rows
        ]
        return replace(self, rows=rows)


def _headings(importer: Importer, raw: tuple[str, ...]) -> dict[str, str]:
    columns = {heading_key(column.heading): column.heading for column in importer.columns}
    result: dict[str, str] = {}
    seen: set[str] = set()
    for text in raw:
        key = heading_key(text)
        if key in seen:
            raise FileError(f"Cột “{text}” có hai lần.")
        if key not in columns:
            allowed = ", ".join(columns.values())
            raise FileError(
                f"Cột “{text}” không có trong mẫu {importer.title}. Các cột: {allowed}."
            )
        seen.add(key)
        result[text] = columns[key]
    if "Tên" not in result.values():
        raise FileError("File cần có cột Tên.")
    return result


def _row_cells(
    row: RawRow,
    importer: Importer,
    headings: dict[str, str],
) -> tuple[dict[str, Cell], list[RowError]]:
    several = {column.heading for column in importer.columns if column.several}
    cells: dict[str, Cell] = {}
    errors: list[RowError] = []
    invalid = {headings[issue] for issue in row.issues if issue is not None}
    if None in row.issues:
        errors.append(RowError(None, "Dòng có nhiều ô hơn số cột."))
    for heading, value in row.cells.items():
        column = headings[heading]
        if isinstance(value, list) and column not in several:
            invalid.add(column)
        else:
            cells[column] = value
    errors.extend(
        RowError(column.heading, f"{column.heading}: cần chữ, số hoặc danh sách chữ.")
        for column in importer.columns
        if column.heading in invalid
    )
    return cells, errors


def _matches(
    names: list[str], *, kind: str, mode: PrivacyMode
) -> tuple[RowStatus, list[vault.NameMatch]]:
    exact: dict[UUID, vault.NameMatch] = {}
    similar: dict[UUID, vault.NameMatch] = {}
    for name in names:
        found = vault.find_duplicates(name, kind=kind, mode=mode)
        exact.update((match.entry_id, match) for match in found.exact)
        similar.update((match.entry_id, match) for match in found.similar)
    if exact:
        return RowStatus.EXISTS, list(exact.values())
    if similar:
        return RowStatus.SIMILAR, list(similar.values())
    return RowStatus.NEW, []


def _fingerprint(rows: list[PreviewRow], data: bytes, *, importer: Importer, kind: FileKind) -> str:
    state = [
        (
            row.status,
            [(match.entry_id.hex, match.name, match.in_trash) for match in row.matches],
            [error.message for error in row.errors],
        )
        for row in rows
    ]
    serial = json.dumps((importer.module, kind, sha256(data).hexdigest(), state))
    return sha256(serial.encode()).hexdigest()


def preview_import(module: str, *, mode: PrivacyMode, file_kind: FileKind, data: bytes) -> Preview:
    if mode is not PrivacyMode.PRIVATE:
        raise ImportNeedsPrivateMode(ImportNeedsPrivateMode.public_message)
    importer = IMPORTERS.get(module)
    raw = read_file(
        data, file_kind=file_kind, headings=[column.heading for column in importer.columns]
    )
    headings = _headings(importer, raw.headings)
    context = ImportContext()
    rows: list[PreviewRow] = []
    checked: list[CheckedRow] = []
    label = _row_label(file_kind)
    for row in raw.rows:
        cells, errors = _row_cells(row, importer, headings)
        values = importer.check(cells, mode=mode, context=context)
        invalid = {error.column for error in errors}
        errors.extend(error for error in values.errors if error.column not in invalid)
        status, matches = _matches(values.names, kind=importer.kind, mode=mode)
        if errors:
            status = RowStatus.ERROR
        for name in values.names:
            context.names_seen.setdefault(normalize_name(name), f"{label.lower()} {row.number}")
        primary = cells.get("Tên")
        rows.append(
            PreviewRow(
                row.number,
                f"{label} {row.number}",
                primary.strip() if isinstance(primary, str) else "",
                status,
                status in (RowStatus.NEW, RowStatus.SIMILAR),
                matches,
                errors,
            )
        )
        checked.append(values)
    names = vault.dedup_primary_names(
        {match.entry_id for row in rows for match in row.matches},
        mode=mode,
    )
    rows = [
        replace(
            row,
            matches=[
                replace(match, name=names.get(match.entry_id, match.name)) for match in row.matches
            ],
        )
        for row in rows
    ]
    return Preview(
        rows,
        _fingerprint(rows, data, importer=importer, kind=file_kind),
        file_kind,
        checked,
        context.people,
    )
