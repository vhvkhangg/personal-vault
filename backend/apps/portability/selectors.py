"""The export read (docs/modules/portability.md → Use cases). Rows come from each
module's exporter, which reads through its selectors: the normal file always in PUBLIC
mode, the NSFW section's file in the mode of the request."""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from hashlib import sha256
from uuid import UUID

from django.utils import timezone

from apps.portability.entry_columns import NSFW_COLUMN, cell_text
from apps.portability.exporters import EXPORTERS, Exporter
from apps.portability.importers import IMPORTERS, CheckedRow, ImportContext, Importer, RowError
from apps.portability.markdown import CANNOT_BE_NSFW, read_upload
from apps.portability.parse import (
    Cell,
    FileError,
    FileKind,
    RawRow,
    Upload,
    heading_key,
    parse_yes_no,
    upload_digest,
)
from apps.portability.render import markdown_file, summary_line
from apps.vault import selectors as vault
from apps.vault.models import Entry
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode
from shared.text import normalize_name

logger = logging.getLogger(__name__)


class CrossSiteExportRefused(VaultError):
    """Another site may not make the browser download the owner's records (they would land
    in the download folder in plain text)."""

    public_message = "Mở trang xuất từ chính app này để xuất dữ liệu."


# `Sec-Fetch-Site` values of a request the owner started here: a link in the app, or the
# address typed in the browser. Browsers without the header are treated as same-site.
OWN_REQUEST_SITES = frozenset({"same-origin", "none"})


@dataclass(frozen=True)
class ExportFile:
    file_name: str
    text: str


def list_exports(*, mode: PrivacyMode, only_nsfw: bool = False) -> list[Exporter]:
    """Every module that can be exported, or those of the NSFW section, with the title of
    its files. The list is the same in both modes; `mode` stays because every selector takes
    it (an architecture test)."""
    if not only_nsfw:
        return EXPORTERS.all()
    return [exporter.in_section() for exporter in EXPORTERS.all() if exporter.nsfw_rows is not None]


def export_module(
    module: str,
    *,
    mode: PrivacyMode,
    only_nsfw: bool = False,
    now: datetime,
    fetch_site: str | None,  # no default: every caller says where the request came from
) -> ExportFile:
    """The module's file, for a request that came from this app (`fetch_site`, the
    `Sec-Fetch-Site` header). The normal one is read in PUBLIC mode whatever `mode` is, so it
    never holds an NSFW entry. The one of the NSFW section holds only those, and its links
    name both kinds; it is read in `mode`, so without the PIN it has no row."""
    exporter = EXPORTERS.get(module)
    file_name, read_as = f"{module}.md", PrivacyMode.PUBLIC
    if only_nsfw:
        exporter = exporter.in_section()
        file_name, read_as = f"{module}-nsfw.md", mode
    if fetch_site is not None and fetch_site not in OWN_REQUEST_SITES:
        raise CrossSiteExportRefused
    rows = list(exporter.rows(mode=read_as))
    if exporter.sort_key is not None:
        rows.sort(key=exporter.sort_key)
    stamp = timezone.localtime(now).strftime("%Y-%m-%d %H:%M")
    logger.info("export module=%s", module)
    return ExportFile(
        file_name=file_name,
        text=markdown_file(
            title=exporter.title,
            summary=summary_line(stamp=stamp, count=len(rows)),
            columns=exporter.columns,
            rows=[row.cells for row in rows],
        ),
    )


NSFW_ROW_NEEDS_PIN = "Mục NSFW: nhập PIN để nhập."
SEE_FILE_NAME = "Nhập PIN để xem tên file."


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
    return {FileKind.CSV: "Dòng", FileKind.JSON: "Mục", FileKind.MARKDOWN: "File"}[file_kind]


@dataclass(frozen=True)
class PreviewRow:
    number: int
    label: str
    name: str
    status: RowStatus
    ticked: bool
    matches: list[vault.NameMatch]
    errors: list[RowError]
    note: str = ""  # without the PIN: the fixed text of a match with a hidden entry

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]

    @property
    def needs_pin(self) -> bool:
        return any(error.message == NSFW_ROW_NEEDS_PIN for error in self.errors)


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
    def nsfw_count(self) -> int:
        """The rows that only wait for the PIN."""
        return sum(row.needs_pin for row in self.rows)

    @property
    def file_error_count(self) -> int:
        """The errors to correct in the file."""
        return self.error_count - self.nsfw_count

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


def _column_keys(importer: Importer) -> dict[str, str]:
    return {
        heading_key(name): column.heading
        for column in importer.columns
        for name in (column.heading, *column.aliases)
    }


def _headings(importer: Importer, raw: tuple[str, ...], columns: dict[str, str]) -> dict[str, str]:
    result: dict[str, str] = {}
    seen: set[str] = set()
    for text in raw:
        column = columns.get(heading_key(text))
        if column is None:
            allowed = ", ".join(column.heading for column in importer.columns)
            raise FileError(
                f"Cột “{text}” không có trong mẫu {importer.title}. Các cột: {allowed}."
            )
        if column in seen:
            raise FileError(f"Cột “{text}” có hai lần.")
        seen.add(column)
        result[text] = column
    if "Tên" not in seen:
        raise FileError("File cần có cột Tên.")
    return result


def _row_cells(
    row: RawRow,
    importer: Importer,
    headings: dict[str, str],
) -> tuple[dict[str, Cell], list[RowError]]:
    several = {column.heading for column in importer.columns if column.several}
    cells: dict[str, Cell] = {}
    errors = [RowError(None, problem) for problem in row.problems]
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


def _nsfw_error(row: RawRow, cells: Mapping[str, Cell], errors: list[RowError]) -> RowError | None:
    """The one error a row that says NSFW shows without the PIN; None for a normal row.
    Anything but a clear "no" counts: a mark the app cannot read may mean yes."""
    if CANNOT_BE_NSFW in row.problems:
        return RowError(None, CANNOT_BE_NSFW)
    column = NSFW_COLUMN.heading
    unreadable = any(error.column == column for error in errors)
    if unreadable or parse_yes_no(cell_text(cells, column)) is not False:
        return RowError(column, NSFW_ROW_NEEDS_PIN)
    return None


def _unnamed_row(row: RawRow, errors: list[RowError], *, file_kind: FileKind) -> PreviewRow:
    """A row that is or may be NSFW, without the PIN: its place in the upload and what is
    wrong. A Markdown file's name is the title, so its number stands for it."""
    is_file = file_kind is FileKind.MARKDOWN
    label = f"{_row_label(file_kind)} {row.number}" if is_file else row.label
    return PreviewRow(row.number, label, "", RowStatus.ERROR, False, [], errors)


def _matches(
    names: list[str], *, kind: str, mode: PrivacyMode
) -> tuple[RowStatus, list[vault.NameMatch], str]:
    """The status, the entries this mode sees, and the fixed text when a hidden one of the
    kind matches (docs/privacy.md → Dedup)."""
    exact: dict[UUID, vault.NameMatch] = {}
    similar: dict[UUID, vault.NameMatch] = {}
    hidden_exact = hidden_similar = False
    for name in names:
        found = vault.find_duplicates(
            name, kind=kind, mode=mode, hidden_among=Entry.objects.filter(kind=kind)
        )
        exact.update((match.entry_id, match) for match in found.exact)
        similar.update((match.entry_id, match) for match in found.similar)
        hidden_exact |= found.nsfw_exact
        hidden_similar |= found.nsfw_similar
    if exact or hidden_exact:
        note = vault.NSFW_EXACT_MESSAGE if hidden_exact else ""
        return RowStatus.EXISTS, list(exact.values()), note
    if similar or hidden_similar:
        note = vault.NSFW_SIMILAR_MESSAGE if hidden_similar else ""
        return RowStatus.SIMILAR, list(similar.values()), note
    return RowStatus.NEW, [], ""


def _fingerprint(
    rows: list[PreviewRow],
    checked: list[CheckedRow],
    people: Mapping[str, UUID | None],
    *,
    importer: Importer,
    upload: Upload,
) -> str:
    state = [
        (
            row.status,
            [(match.entry_id.hex, match.name, match.in_trash) for match in row.matches],
            [error.message for error in row.errors],
            row.note,
            [ref.hex for ref in item.references],
        )
        for row, item in zip(rows, checked, strict=True)
    ]
    resolved_people = [
        (name, person_id.hex if person_id is not None else None)
        for name, person_id in sorted(people.items())
    ]
    serial = json.dumps((importer.module, upload_digest(upload), state, resolved_people))
    return sha256(serial.encode()).hexdigest()


def preview_import(module: str, *, mode: PrivacyMode, upload: Upload) -> Preview:
    """What the file would do. Without the PIN a row that says NSFW, or that could not be
    laid out, is an error without a name, and nothing else in it is read."""
    importer = IMPORTERS.get(module)
    columns = _column_keys(importer)
    raw = read_upload(
        upload, columns=columns, long_text=importer.long_text, keep_unknown=importer.keep_unknown
    )
    headings = (
        {heading: heading for heading in raw.headings}
        if upload.file_kind is FileKind.MARKDOWN
        else _headings(importer, raw.headings, columns)
    )
    context = ImportContext()
    rows: list[PreviewRow] = []
    checked: list[CheckedRow] = []
    for row in raw.rows:
        cells, errors = _row_cells(row, importer, headings)
        if mode is not PrivacyMode.PRIVATE:
            refused = _nsfw_error(row, cells, errors)
            # The mark of a row the reader could not lay out cannot be trusted.
            if refused is not None or row.problems or None in row.issues:
                shown = errors if refused is None else [refused]
                if refused is None and upload.file_kind is FileKind.MARKDOWN:
                    shown[-1] = replace(shown[-1], message=f"{shown[-1].message} {SEE_FILE_NAME}")
                rows.append(_unnamed_row(row, shown, file_kind=upload.file_kind))
                checked.append(CheckedRow(None, [], []))
                continue
        values = (
            CheckedRow(None, [], [])
            if row.problems and not row.cells
            else importer.check(cells, mode=mode, context=context)
        )
        invalid = {error.column for error in errors}
        errors.extend(error for error in values.errors if error.column not in invalid)
        status, matches, note = _matches(values.names, kind=importer.kind, mode=mode)
        if errors:
            status = RowStatus.ERROR
        for name in values.names:
            context.names_seen.setdefault(normalize_name(name), row.reference)
        primary = cells.get("Tên")
        rows.append(
            PreviewRow(
                row.number,
                row.label,
                primary.strip() if isinstance(primary, str) else "",
                status,
                status in (RowStatus.NEW, RowStatus.SIMILAR),
                matches,
                errors,
                note,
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
                replace(match, name=names[match.entry_id])
                for match in row.matches
                if match.entry_id in names
            ],
        )
        for row in rows
    ]
    return Preview(
        rows,
        _fingerprint(rows, checked, context.people, importer=importer, upload=upload),
        upload.file_kind,
        checked,
        context.people,
    )
