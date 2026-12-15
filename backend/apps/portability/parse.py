"""Shared import input and CSV/JSON reading without Django."""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from unicodedata import normalize

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 1000
# The byte limit bounds a single CSV cell as well as the whole file.
csv.field_size_limit(max(csv.field_size_limit(), MAX_BYTES))
TOO_LARGE = "File quá lớn: tối đa 2 MB và 1.000 dòng. Chia thành nhiều file."
TOO_LARGE_MARKDOWN = "Các file quá lớn: tối đa 2 MB và 1.000 file mỗi lần. Chia thành nhiều lần."
MIXED_FILES = "Chọn một file .csv hoặc .json, hoặc một hay nhiều file .md."
NO_ROWS = "File không có dòng nào để nhập."
NO_UTF8 = (
    "File không phải UTF-8. Trong Excel chọn Lưu thành “CSV UTF-8 (Comma delimited)” "
    "rồi tải lên lại."
)
JSON_SHAPE = 'File JSON cần là một danh sách, mỗi mục có dạng {"Tên": "…"}.'
_NON_JSON_NUMBER = object()


class FileKind(StrEnum):
    CSV = "csv"
    JSON = "json"
    MARKDOWN = "md"


type Cell = str | list[str] | None
type KeepUnknown = Callable[[str, str], str]


@dataclass(frozen=True)
class UploadFile:
    name: str
    data: bytes


@dataclass(frozen=True)
class Upload:
    file_kind: FileKind
    files: tuple[UploadFile, ...]


def upload_digest(upload: Upload) -> str:
    files = [(file.name, sha256(file.data).hexdigest()) for file in upload.files]
    return sha256(json.dumps((upload.file_kind, files)).encode()).hexdigest()


@dataclass(frozen=True)
class RawRow:
    number: int
    cells: dict[str, Cell]
    label: str
    reference: str
    issues: tuple[str | None, ...] = ()  # column with an invalid value, or a wide CSV row
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class RawFile:
    headings: tuple[str, ...]
    rows: list[RawRow]


class FileError(ValueError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def heading_key(text: str) -> str:
    return normalize("NFC", " ".join(text.casefold().split()))


def _separator(first: str, headings: Sequence[str]) -> str:
    known = {heading_key(heading) for heading in headings}

    def score(sep: str) -> int:
        cells = next(csv.reader([first], delimiter=sep), [])
        return len({heading_key(cell) for cell in cells} & known)

    return max(
        (",", ";", "\t"),
        key=score,
    )


def _csv_file(text: str, headings: Sequence[str]) -> RawFile:
    stream = io.StringIO(text, newline="")
    separator = _separator(stream.readline(), headings)
    stream.seek(0)
    reader = csv.reader(stream, delimiter=separator, strict=True)
    rows: list[RawRow] = []
    try:
        columns = tuple(next(reader, []))
        for number, cells in enumerate(reader, start=2):
            paired = list(zip(columns, cells, strict=False))
            extra = len(cells) > len(columns) or any(
                cell.strip() for column, cell in paired if not column.strip()
            )
            if not extra and not any(cell.strip() for cell in cells):
                continue
            values: dict[str, Cell] = {column: cell for column, cell in paired if column.strip()}
            rows.append(
                RawRow(number, values, f"Dòng {number}", f"dòng {number}", (None,) if extra else ())
            )
            if len(rows) > MAX_ROWS:
                raise FileError(TOO_LARGE)
    except csv.Error:
        raise FileError(f"File CSV bị lỗi ở dòng {reader.line_num}.") from None
    return RawFile(tuple(column for column in columns if column.strip()), rows)


@dataclass(frozen=True)
class _JSONObject:
    pairs: list[tuple[str, object]]


@dataclass(frozen=True)
class _Number:
    token: str


def clean_text(value: str) -> str | None:
    if any("\ud800" <= char <= "\udfff" for char in value):
        return None  # JSON escapes can yield lone surrogates that UTF-8 and SQLite cannot store.
    return normalize("NFC", value)


def _cell(value: object) -> Cell:
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, _Number):
        return value.token
    if isinstance(value, list):
        texts = [clean_text(item) for item in value if isinstance(item, str)]
        if len(texts) == len(value) and all(item is not None for item in texts):
            return [item for item in texts if item is not None]
    return None


def _json_file(text: str) -> RawFile:
    try:
        items: object = json.loads(
            text,
            object_pairs_hook=_JSONObject,
            parse_int=_Number,
            parse_float=_Number,
            parse_constant=lambda _: _NON_JSON_NUMBER,
        )
    except json.JSONDecodeError as error:
        raise FileError(f"File JSON bị lỗi ở dòng {error.lineno}.") from None
    except RecursionError:
        raise FileError("File JSON bị lỗi ở dòng 1.") from None
    if not isinstance(items, list):
        raise FileError(JSON_SHAPE)
    if len(items) > MAX_ROWS:
        raise FileError(TOO_LARGE)
    headings: dict[str, str] = {}
    rows: list[RawRow] = []
    for number, item in enumerate(items, start=1):
        if not isinstance(item, _JSONObject):
            raise FileError(JSON_SHAPE)
        cells: dict[str, Cell] = {}
        keys: set[str] = set()
        issues: list[str] = []
        for raw_heading, value in item.pairs:
            heading = clean_text(raw_heading)
            if heading is None:
                raise FileError("File JSON bị lỗi ở dòng 1.")
            key = heading_key(heading)
            if key in keys:
                raise FileError(f"Cột “{heading}” có hai lần.")
            keys.add(key)
            heading = headings.setdefault(key, heading)
            cell = _cell(value)
            if cell is None and value is not None:
                issues.append(heading)
            else:
                cells[heading] = cell
        rows.append(RawRow(number, cells, f"Mục {number}", f"mục {number}", tuple(issues)))
    return RawFile(tuple(headings.values()), rows)


def read_file(data: bytes, *, file_kind: FileKind, headings: Sequence[str]) -> RawFile:
    if len(data) > MAX_BYTES:
        raise FileError(TOO_LARGE)
    try:
        text = normalize("NFC", data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise FileError(NO_UTF8) from None
    parsed = _csv_file(text, headings) if file_kind is FileKind.CSV else _json_file(text)
    if not parsed.rows:
        raise FileError(NO_ROWS)
    return parsed


def read_upload(
    upload: Upload, *, columns: Mapping[str, str], long_text: str, keep_unknown: KeepUnknown
) -> RawFile:
    if upload.file_kind is FileKind.MARKDOWN:
        from apps.portability.markdown import read_markdown

        return read_markdown(
            upload.files, columns=columns, long_text=long_text, keep_unknown=keep_unknown
        )
    if len(upload.files) != 1:
        raise FileError(MIXED_FILES if upload.files else NO_ROWS)
    return read_file(upload.files[0].data, file_kind=upload.file_kind, headings=tuple(columns))


def split_several(text: Cell, seps: str) -> list[str]:
    parts = re.split(f"[{re.escape(seps)}]", text) if isinstance(text, str) else text or []
    return [value for part in parts if (value := part.strip())]


def parse_yes_no(text: str) -> bool | None:
    key = heading_key(text)
    if key in {"✓", "★", "x", "có", "1", "true"}:
        return True
    if key in {"", "không", "0", "false"}:
        return False
    return None


def parse_int(text: str, *, low: int, high: int | None = None) -> int | None:
    text = text.strip()
    if not re.fullmatch(r"[+-]?\d+", text):
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value >= low and (high is None or value <= high) else None


def match_label(text: str, labels: Mapping[str, str]) -> str | None:
    key = heading_key(text)
    return next((value for value, label in labels.items() if heading_key(label) == key), None)


def split_credit(text: str) -> tuple[str, str | None]:
    match = re.fullmatch(r"(.*)\(([^()]*)\)\s*", text, flags=re.DOTALL)
    return (match[1].strip(), match[2].strip()) if match else (text.strip(), None)
