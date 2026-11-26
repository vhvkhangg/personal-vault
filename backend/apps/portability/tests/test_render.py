"""The markdown file of an export (docs/modules/portability.md → What a file looks like)."""

import unicodedata

from apps.portability.render import cell, markdown_file


def test_a_cell_is_one_escaped_line() -> None:
    assert cell("  A | B \\ C\nD\r\n\tE  ") == "A \\| B \\\\ C D E"
    word = "Phở Đà Nẵng"
    assert cell(unicodedata.normalize("NFD", word)) == unicodedata.normalize("NFC", word)
    assert cell("") == ""


def test_a_file_has_a_heading_a_summary_and_a_table() -> None:
    text = markdown_file(
        title="Truyện",
        summary="3 mục",
        columns=("Tên", "Năm"),
        rows=[("A|B", "2020"), ("C", "")],
    )
    assert text == ("# Truyện\n\n3 mục\n\n| Tên | Năm |\n|:---|:---|\n| A\\|B | 2020 |\n| C |  |\n")


def test_a_file_without_rows_says_so() -> None:
    text = markdown_file(title="Phim", summary="0 mục", columns=("Tên",), rows=[])
    assert text == "# Phim\n\n0 mục\n\nKhông có mục nào.\n"
