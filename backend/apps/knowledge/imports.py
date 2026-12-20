"""Validate and write one imported note at a time."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from apps.knowledge.models import NOTE_BODY_MAX, Note
from apps.knowledge.services import InvalidNoteBody, clean_body, create_note
from apps.portability.entry_columns import (
    FLAG_COLUMNS,
    NAME_COLUMNS,
    TAG_COLUMN,
    EntryValues,
    cell_text,
    check_entry_cells,
    write_entry_extras,
)
from apps.portability.importers import CheckedRow, Column, ImportContext, Importer, RowError
from apps.portability.markdown import as_frontmatter
from apps.portability.parse import Cell
from shared.privacy import PrivacyMode
from shared.text import grouped_integer


@dataclass(frozen=True)
class NoteValues:
    entry: EntryValues
    body: str


def check(cells: Mapping[str, Cell], *, mode: PrivacyMode, context: ImportContext) -> CheckedRow:
    entry, errors = check_entry_cells(cells, mode=mode, context=context)
    try:
        body = clean_body(cell_text(cells, "Nội dung"))
    except InvalidNoteBody:
        errors.append(
            RowError(
                "Nội dung",
                f"Nội dung: dài quá {grouped_integer(NOTE_BODY_MAX)} ký tự. "
                "Hãy tách thành nhiều ghi chú.",
            )
        )
        body = ""
    return CheckedRow(NoteValues(entry, body), errors, entry.names)


def write(values: object, *, mode: PrivacyMode, now: datetime, context: ImportContext) -> UUID:
    if not isinstance(values, NoteValues):
        raise TypeError("expected validated note values")
    entry = values.entry
    note = create_note(
        names=entry.new_names(),
        body=values.body,
        nsfw=entry.nsfw,
        sensitivity_override=entry.sensitivity_override,
        mode=mode,
        now=now,
    )
    write_entry_extras(note.id, entry, mode=mode, now=now)
    return note.id


IMPORTER = Importer(
    module="notes",
    title="Ghi chú",
    noun="ghi chú",
    kind=Note.entry_kind(),
    columns=(
        replace(
            NAME_COLUMNS[0],
            how="Tiêu đề ghi chú",
            example="Cách pha cà phê phin",
            aliases=("title", "Tiêu đề"),
        ),
        replace(NAME_COLUMNS[1], example="Pha phin"),
        replace(TAG_COLUMN, example="Ẩm Thực"),
        *FLAG_COLUMNS,
        Column(
            "Nội dung", False, False, "Markdown, giữ xuống dòng, tối đa 200 000 ký tự", "## Dụng cụ"
        ),
    ),
    long_text="Nội dung",
    keep_unknown=as_frontmatter,
    check=check,
    write=write,
)
