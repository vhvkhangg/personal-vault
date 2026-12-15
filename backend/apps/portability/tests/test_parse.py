"""The import file grammar and cell helpers."""

import json
from unicodedata import normalize

import pytest

from apps.portability.parse import (
    MAX_BYTES,
    FileError,
    FileKind,
    RawFile,
    heading_key,
    match_label,
    parse_int,
    parse_yes_no,
    read_file,
    split_credit,
    split_several,
)

HEADINGS = ("Tên", "Tên khác", "Nhận xét")


def read(text: str, kind: FileKind = FileKind.CSV) -> RawFile:
    return read_file(text.encode(), file_kind=kind, headings=HEADINGS)


@pytest.mark.parametrize("bom", ["", "\ufeff"])
@pytest.mark.parametrize("sep", [",", ";", "\t"])
def test_csv_dialect_and_spreadsheet_row_numbers(bom: str, sep: str) -> None:
    file = read(f'{bom}Tên{sep}Nhận xét\r\nTruyện{sep}"a{sep}b\r\nc"\r\n\r\nHai{sep}đẹp\r\n')
    assert file.headings == ("Tên", "Nhận xét")
    assert [(r.number, r.cells["Nhận xét"]) for r in file.rows] == [
        (2, f"a{sep}b\r\nc"),
        (4, "đẹp"),
    ]
    assert file.rows[0].cells["Tên"] == "Truyện"


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        (FileKind.CSV, normalize("NFD", "Tên\nSách\n")),
        (FileKind.JSON, r'[{"Te\u0302n":"Sa\u0301ch"}]'),
    ],
)
def test_import_normalizes_headings_and_cells_to_nfc(kind: FileKind, text: str) -> None:
    file = read(text, kind)
    assert file.headings == ("Tên",)
    assert file.rows[0].cells == {"Tên": "Sách"}


def test_heading_and_label_matching_preserve_accents() -> None:
    assert heading_key("  TÊN   khác ") == "tên khác"
    assert match_label("  TRUYỆN    CHỮ ", {"text": "Truyện chữ"}) == "text"
    assert match_label("Truyen chu", {"text": "Truyện chữ"}) is None


def test_too_many_cells_and_json_value_types_are_row_errors() -> None:
    assert read("Tên\nA,B\nC").rows[0].issues == (None,)
    raw = read(
        '[{"Tên": "A", "Tên khác": ["S", "T"], "Nhận xét": true},'
        '{"Tên": 12, "Tên khác": null, "Nhận xét": {}},'
        '{"Tên": "C", "Tên khác": ["U",4]}]',
        FileKind.JSON,
    )
    assert raw.rows[0].cells == {"Tên": "A", "Tên khác": ["S", "T"], "Nhận xét": "true"}
    assert raw.rows[1].cells == {"Tên": "12", "Tên khác": None}
    assert raw.rows[1].issues == ("Nhận xét",)
    assert raw.rows[2].issues == ("Tên khác",)
    assert [row.number for row in raw.rows] == [1, 2, 3]


@pytest.mark.parametrize(
    ("data", "kind", "message"),
    [
        (b"\xff", FileKind.CSV, "File không phải UTF-8."),
        (b'T\xc3\xaan\n"A\nB', FileKind.CSV, "File CSV bị lỗi ở dòng 3."),
        (b"[\n  ?\n]", FileKind.JSON, "File JSON bị lỗi ở dòng 2."),
        (b'{"title": "A"}', FileKind.JSON, "File JSON cần là một danh sách"),
        (b"[{}, 1]", FileKind.JSON, "File JSON cần là một danh sách"),
        (b"[]", FileKind.JSON, "File không có dòng nào để nhập."),
        ("Tên\n\n".encode(), FileKind.CSV, "File không có dòng nào để nhập."),
        (b"A" * (MAX_BYTES + 1), FileKind.CSV, "File quá lớn"),
        (("Tên\n" + "A\n" * 1001).encode(), FileKind.CSV, "File quá lớn"),
        (json.dumps([{"Tên": "A"}] * 1001).encode(), FileKind.JSON, "File quá lớn"),
    ],
)
def test_file_errors(data: bytes, kind: FileKind, message: str) -> None:
    with pytest.raises(FileError) as caught:
        read_file(data, file_kind=kind, headings=HEADINGS)
    assert message in caught.value.message


@pytest.mark.parametrize("text", ["✓", "★", "x", " CÓ ", "1", "TRUE"])
def test_yes(text: str) -> None:
    assert parse_yes_no(text) is True


@pytest.mark.parametrize("text", ["", " KHÔNG ", "0", "false"])
def test_no(text: str) -> None:
    assert parse_yes_no(text) is False


def test_number_and_several_value_helpers() -> None:
    assert parse_yes_no("co") is None
    assert parse_int(" 1000 ", low=1000, high=2100) == 1000
    assert parse_int("2100", low=1000, high=2100) == 2100
    for value in ("20l5", "2101", "999", "2015.0", "2_015"):
        assert parse_int(value, low=1000, high=2100) is None
    assert split_several("A,B; C; ", ";") == ["A,B", "C"]
    assert split_several("A,B; C; ", ";,") == ["A", "B", "C"]
    assert split_credit("A (B) (Họa sĩ)") == ("A (B)", "Họa sĩ")
    assert split_credit("A (vai Nhân vật)") == ("A", "vai Nhân vật")
    assert split_credit("A") == ("A", None)
