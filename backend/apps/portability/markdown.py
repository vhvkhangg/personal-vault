"""Read Markdown frontmatter and body as import cells without building YAML objects."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import PurePath
from typing import cast
from unicodedata import normalize

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from apps.portability.parse import (
    MAX_BYTES,
    MAX_ROWS,
    MIXED_FILES,
    NO_ROWS,
    TOO_LARGE_MARKDOWN,
    Cell,
    FileError,
    FileKind,
    KeepUnknown,
    RawFile,
    RawRow,
    Upload,
    UploadFile,
    clean_text,
    heading_key,
    parse_yes_no,
    read_file,
)
from apps.portability.render import has_export_summary
from shared.text import normalize_name, vietnamese_sort_key

_NO_UTF8 = "File không phải UTF-8. Lưu lại file bằng UTF-8 rồi tải lên lại."
_OWN_EXPORT = (
    "File này do app xuất ra để đọc (nhiều mục trong một bảng) nên không nhập lại được. "
    "Để thêm mục, dùng mỗi mục một file .md; để chuyển dữ liệu sang máy kia, dùng đồng bộ."
)
_NOT_CLOSED = "Frontmatter: thiếu dòng --- đóng phần đầu file."
_NOT_MAPPING = "Frontmatter: mỗi dòng ghi “Cột: giá trị”."
_YAML_SYNTAX = "Frontmatter: lỗi cú pháp ở dòng {line} của file. Mỗi dòng ghi “Cột: giá trị”."
_CANNOT_BE_NSFW = (
    "NSFW: loại mục này không đánh dấu NSFW được. Bỏ dòng NSFW trong file nếu muốn nhập như "
    "mục thường."
)
_TAG = "tag:yaml.org,2002:"
_SCALAR_TAGS = {_TAG + name for name in ("str", "int", "float", "bool", "timestamp")}
_CLOSE = re.compile(r"^(?:---|\.\.\.)(?:\n|\Z)", re.MULTILINE)
_LEADING_BLANKS = re.compile(r"\A(?:[^\S\n]*\n)*")
_H1 = re.compile(r"^# (.+)$")
_HEADING = re.compile(r"^#{1,6} (.+)$")
_ALIAS_VALUE = re.compile(r"\s*:\s*\*[A-Za-z0-9_-]+")


# Pattern: Strategy — each importer chooses how to preserve unrecognised frontmatter.
def after_text(text: str, kept_lines: str) -> str:
    if not kept_lines:
        return text
    prefix = f"{text}\n\n" if text else ""
    return f"{prefix}Thông tin khác từ file:\n{kept_lines}"


def as_frontmatter(text: str, kept_lines: str) -> str:
    if not kept_lines:
        return text
    suffix = f"\n\n{text}" if text else ""
    return f"---\n{kept_lines}\n---{suffix}"


def _split(text: str) -> tuple[str, str]:
    first, _, rest = text.partition("\n")
    if first != "---":
        return "", text
    close = _CLOSE.search(rest)
    if close is None:
        raise FileError(_NOT_CLOSED)
    return rest[: close.start()].removesuffix("\n"), rest[close.end() :]


def _pairs(text: str) -> list[tuple[Node, Node]]:
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        if error.context and error.context.startswith("while scanning"):
            # For scanner errors the token starts here, even if detection happens later.
            mark = error.context_mark or mark
        raise FileError(_YAML_SYNTAX.format(line=mark.line + 2 if mark else 2)) from None
    except RecursionError, yaml.YAMLError:
        raise FileError(_YAML_SYNTAX.format(line=2)) from None
    if root is None:
        return []
    if not isinstance(root, MappingNode):
        raise FileError(_NOT_MAPPING)
    return cast("list[tuple[Node, Node]]", root.value)


def _scalar(node: Node) -> str | None:
    if isinstance(node, ScalarNode) and (text := clean_text(node.value)) is not None:
        if node.tag == _TAG + "null":
            return None
        if node.tag in _SCALAR_TAGS:
            return text
    raise ValueError


def _says_no(node: Node) -> bool:
    """A "no" as every yes/no column reads it, or YAML's own `no`. Anything else, readable
    or not, may be the owner's mark."""
    try:
        text = _scalar(node) or ""
    except ValueError:
        return False
    return parse_yes_no(text) is False or heading_key(text) == "no"


def _cell(node: Node) -> Cell:
    if not (isinstance(node, SequenceNode) and node.tag == _TAG + "seq"):
        return _scalar(node)
    values: list[str] = []
    remaining = MAX_BYTES
    for item in node.value:
        # A flat list of aliases can reuse a large scalar many times. Bound the text
        # passed to validation even when those aliases occupy little space on disk.
        if isinstance(item, ScalarNode):
            remaining -= len(item.value)
        if remaining < 0:
            raise ValueError
        if (value := _scalar(item)) is not None:
            values.append(value)
    return values


def _written(text: str, key: ScalarNode, value: Node) -> str:
    end = value.end_mark.index
    if value.start_mark.index < key.end_mark.index:
        # An alias shares the anchor's node and marks. Keep the alias's own spelling.
        alias = _ALIAS_VALUE.match(text, key.end_mark.index)
        end = alias.end() if alias else key.end_mark.index
    return text[key.start_mark.index : end].rstrip()


def _first_line(body: str) -> tuple[str, str]:
    first, _, rest = _LEADING_BLANKS.sub("", body, count=1).partition("\n")
    return first, rest


def _title_and_body(title: Cell, body: str, *, long_text: str, filename: str) -> tuple[Cell, str]:
    has_title = title is not None and title != ""
    first, rest = _first_line(body)
    if match := _H1.fullmatch(first):
        heading = match[1].strip()
        if heading and (
            not has_title
            or (isinstance(title, str) and normalize_name(title) == normalize_name(heading))
        ):
            if not has_title:
                title = heading
            body = rest
    first, rest = _first_line(body)
    if (match := _HEADING.fullmatch(first)) and heading_key(match[1]) == heading_key(long_text):
        body = rest
    if title is None or title == "":
        title = normalize("NFC", PurePath(filename).stem)
    return title, body.strip()


def _row(
    file: UploadFile,
    number: int,
    *,
    columns: Mapping[str, str],
    long_text: str,
    keep_unknown: KeepUnknown,
) -> RawRow:
    reference = f"file “{file.name}”"
    try:
        content = file.data.decode("utf-8-sig")
        text, body = _split(normalize("NFC", content).replace("\r\n", "\n").replace("\r", "\n"))
        if has_export_summary(body):
            return RawRow(number, {}, file.name, reference, problems=(_OWN_EXPORT,))
        pairs = _pairs(text)
    except UnicodeDecodeError:
        return RawRow(number, {}, file.name, reference, problems=(_NO_UTF8,))
    except FileError as error:
        return RawRow(number, {}, file.name, reference, problems=(error.message,))

    cells: dict[str, Cell] = {}
    seen: set[tuple[bool, str]] = set()
    issues: list[str] = []
    problems: list[str] = []
    kept: list[str] = []
    for key, value in pairs:
        if not isinstance(key, ScalarNode) or (name := clean_text(key.value)) is None:
            return RawRow(number, {}, file.name, reference, problems=(_NOT_MAPPING,))
        column = columns.get(heading_key(name))
        identity = (column is not None, column or name)
        if identity in seen:
            problems.append(f"Frontmatter: “{name}” có hai lần.")
            continue
        seen.add(identity)
        if column is None:
            # Kept as text, the mark would be lost and the entry would show without the PIN.
            if heading_key(name) == "nsfw" and not _says_no(value):
                problems.append(_CANNOT_BE_NSFW)
            kept.append(_written(text, key, value))
        else:
            try:
                cells[column] = _cell(value)
            except ValueError:
                issues.append(column)

    title = cells.get("Tên")
    if isinstance(title, str):
        title = title.strip()
    cells["Tên"], body = _title_and_body(title, body, long_text=long_text, filename=file.name)
    front = cells.get(long_text)
    if not isinstance(front, list):
        written = (front or "").strip()
        if written and body:
            problems.append(
                f"{long_text}: ghi ở frontmatter hoặc phần thân file, không ghi cả hai."
            )
        cells[long_text] = keep_unknown(written or body, "\n".join(kept))
    return RawRow(number, cells, file.name, reference, tuple(issues), tuple(problems))


def read_markdown(
    files: Sequence[UploadFile],
    *,
    columns: Mapping[str, str],
    long_text: str,
    keep_unknown: KeepUnknown,
) -> RawFile:
    if len(files) > MAX_ROWS or sum(len(file.data) for file in files) > MAX_BYTES:
        raise FileError(TOO_LARGE_MARKDOWN)
    if not files:
        raise FileError(NO_ROWS)
    ordered = sorted(files, key=lambda file: (vietnamese_sort_key(file.name), file.name))
    rows = [
        _row(file, number, columns=columns, long_text=long_text, keep_unknown=keep_unknown)
        for number, file in enumerate(ordered, start=1)
    ]
    headings = dict.fromkeys(heading for row in rows for heading in (*row.cells, *row.issues))
    return RawFile(tuple(heading for heading in headings if heading is not None), rows)


def read_upload(
    upload: Upload, *, columns: Mapping[str, str], long_text: str, keep_unknown: KeepUnknown
) -> RawFile:
    if upload.file_kind is FileKind.MARKDOWN:
        return read_markdown(
            upload.files, columns=columns, long_text=long_text, keep_unknown=keep_unknown
        )
    if len(upload.files) != 1:
        raise FileError(MIXED_FILES if upload.files else NO_ROWS)
    return read_file(upload.files[0].data, file_kind=upload.file_kind, headings=tuple(columns))
