"""The markdown file of an export (docs/modules/portability.md → What a file looks like)."""

import unicodedata

from apps.portability.render import cell, has_export_summary, markdown_file, summary_line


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


def test_summary_line_round_trips_with_export_detection() -> None:
    line = summary_line(stamp="2026-11-26 14:05", count=3)
    assert line == "Xuất lúc 2026-11-26 14:05 (giờ Việt Nam) · 3 mục"
    # A file exported before the scope went is still told apart from the owner's own text.
    for scope in ("", " · chỉ mục công khai", " · gồm cả mục riêng tư"):
        assert has_export_summary(f"# Ghi chú\n\n{line}{scope}\n\n| Tên |\n")
        assert has_export_summary(f"{line}{scope} \t\n")
        assert not has_export_summary(f"Trong bài có nhắc {line}{scope} như một ví dụ.\n")
    assert not has_export_summary(f"{line} · phạm vi khác\n")
    assert not has_export_summary("Xuất lúc sáng nay, ghi lại bảng:\n\n| A | B |\n|:---|:---|\n")
