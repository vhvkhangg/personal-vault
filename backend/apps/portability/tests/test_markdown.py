"""Read Obsidian-style Markdown as rows without Django."""

from __future__ import annotations

import pytest

from apps.portability import parse
from apps.portability.markdown import after_text, as_frontmatter, read_upload

TOO_LARGE = "Các file quá lớn: tối đa 2 MB và 1.000 file mỗi lần. Chia thành nhiều lần."
OWN_EXPORT = (
    "File này do app xuất ra để đọc (nhiều mục trong một bảng) nên không nhập lại được. "
    "Để thêm mục, dùng mỗi mục một file .md; để chuyển dữ liệu sang máy kia, dùng đồng bộ."
)


def read(*files: tuple[str, bytes], notes: bool = False) -> parse.RawFile:
    long_text = "Nội dung" if notes else "Nhận xét"
    columns = {
        "tên": "Tên",
        "title": "Tên",
        "tên khác": "Tên khác",
        "aliases": "Tên khác",
        "tag": "Tag",
        "tags": "Tag",
        "điểm": "Điểm",
        "yêu thích": "Yêu thích",
        parse.heading_key(long_text): long_text,
    }
    if notes:
        columns["tiêu đề"] = "Tên"
    return read_upload(
        parse.Upload(parse.FileKind.MARKDOWN, tuple(parse.UploadFile(*file) for file in files)),
        columns=columns,
        long_text=long_text,
        keep_unknown=as_frontmatter if notes else after_text,
    )


@pytest.mark.parametrize(
    ("data", "name", "body"),
    [
        ("\n  Đoạn đầu.\n\n", "Tên file", "Đoạn đầu."),
        ("\n# Tên đề mục\n\nTóm tắt.\n", "Tên đề mục", "Tóm tắt."),
        ("---\nTên: Hạ Vũ\n---\n# HẠ VŨ\n\nĐoạn sau.", "Hạ Vũ", "Đoạn sau."),
        ("---\nTên: Hạ Vũ\n---\n# Mục khác\n\nĐoạn sau.", "Hạ Vũ", "# Mục khác\n\nĐoạn sau."),
        ("# Hạ Vũ\n\n##  NHẬN   XÉT\nĐoạn sau.", "Hạ Vũ", "Đoạn sau."),
        ("Đoạn đầu.\n## Nhận xét\nĐoạn sau.", "Tên file", "Đoạn đầu.\n## Nhận xét\nĐoạn sau."),
        ("---\nTên:\n---\n", "Tên file", ""),
        ("", "Tên file", ""),
        ("---\n---\nĐoạn sau.", "Tên file", "Đoạn sau."),
        ("---\nNhận xét: Đoạn sau.\n...\n", "Tên file", "Đoạn sau."),
    ],
)
def test_title_and_review_rules(data: str, name: str, body: str) -> None:
    parsed = read(("Tên file.md", data.encode()))
    (row,) = parsed.rows
    assert row.cells == {"Tên": name, "Nhận xét": body}
    assert not row.problems
    assert not row.issues


def test_notes_use_title_alias_and_drop_a_leading_body_label() -> None:
    (row,) = read(
        ("Bài.md", "---\nTIÊU đề: Hạ Vũ\n---\n###### Nội dung\nGhi ở đây.".encode()),
        notes=True,
    ).rows
    assert row.cells == {"Tên": "Hạ Vũ", "Nội dung": "Ghi ở đây."}


def test_frontmatter_keeps_scalar_spelling_lists_and_nulls() -> None:
    source = (
        "---\n TiTLE : Tựa\n aliases: A; B\n tags: [một, 2026-03-01, null, true]\n"
        " '  ĐIỂM ': 9.5\n Yêu   thích: true\n Nhận xét: ~\n---"
    )
    (row,) = read(("m.md", source.encode())).rows
    assert row.cells == {
        "Tên": "Tựa",
        "Tên khác": "A; B",
        "Tag": ["một", "2026-03-01", "true"],
        "Điểm": "9.5",
        "Yêu thích": "true",
        "Nhận xét": "",
    }
    assert not row.issues


def test_bom_crlf_cr_and_nfc_are_normalized() -> None:
    source = "\ufeff---\r\ntitle: Chuye\u0323\u0302n\r---\r\nMột\rHai"
    (row,) = read(("m.MD", source.encode())).rows
    assert row.cells == {"Tên": "Chuyện", "Nhận xét": "Một\nHai"}


@pytest.mark.parametrize(
    "value",
    [
        "{tên: A}",
        "[[a]]",
        "[{a: b}]",
        "!!python/object:builtins.object {}",
        "!x A",
        '"\\uD800"',
        '!!null "\\uD800"',
    ],
)
def test_known_values_of_unsupported_shape_are_column_issues(value: str) -> None:
    (row,) = read(("m.md", f"---\ntags: {value}\n---\n".encode())).rows
    assert row.issues == ("Tag",)


@pytest.mark.parametrize(
    ("notes", "body", "expected"),
    [
        (False, "Thân", "Thân\n\nThông tin khác từ file:\n"),
        (False, "", "Thông tin khác từ file:\n"),
        (True, "Thân", "---\n"),
        (True, "", "---\n"),
    ],
)
def test_unknown_fields_keep_written_text_and_order(notes: bool, body: str, expected: str) -> None:
    unknown = 'nguồn: "A" # ghi chú\ncssclasses:\n  - trái\n  - phải\nbìa: !x url'
    source = f"---\n{unknown}\ntitle: Tên\n---\n{body}"
    (row,) = read(("m.md", source.encode()), notes=notes).rows
    clean_unknown = unknown.replace(" # ghi chú", "")
    if notes:
        assert row.cells["Nội dung"] == expected + clean_unknown + "\n---" + (
            "\n\n" + body if body else ""
        )
    else:
        assert row.cells["Nhận xét"] == expected + clean_unknown


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"---\nx: 1", "Frontmatter: thiếu dòng --- đóng phần đầu file."),
        (
            "---\nĐiểm: 9.5\nTrạng thái Đã đọc\n---".encode(),
            "Frontmatter: lỗi cú pháp ở dòng 3 của file. Mỗi dòng ghi “Cột: giá trị”.",
        ),
        (
            "---\nTác giả: A\nTrạng thái Đã đọc\nĐiểm: 9.5\n---".encode(),
            "Frontmatter: lỗi cú pháp ở dòng 3 của file. Mỗi dòng ghi “Cột: giá trị”.",
        ),
        (
            b'---\na: "x\nb: 3\n---',
            "Frontmatter: lỗi cú pháp ở dòng 2 của file. Mỗi dòng ghi “Cột: giá trị”.",
        ),
        (b"---\n[a,b]\n---", "Frontmatter: mỗi dòng ghi “Cột: giá trị”."),
        (b"---\n? [a,b]\n: value\n---", "Frontmatter: mỗi dòng ghi “Cột: giá trị”."),
        ("---\nTên: A\ntitle: B\n---".encode(), "Frontmatter: “title” có hai lần."),
        (b"---\nx: A\nx: B\n---", "Frontmatter: “x” có hai lần."),
        (b"\xff", "File không phải UTF-8. Lưu lại file bằng UTF-8 rồi tải lên lại."),
        (
            "---\nNhận xét: A\n---\nB".encode(),
            "Nhận xét: ghi ở frontmatter hoặc phần thân file, không ghi cả hai.",
        ),
    ],
)
def test_file_problems_leave_other_files_available_for_validation(
    data: bytes, problem: str
) -> None:
    bad, good = read(("b.md", "Nội dung.".encode()), ("a.md", data)).rows
    assert bad.problems == (problem,)
    assert good.cells["Tên"] == "b"
    assert not good.problems


def test_recursive_and_expanding_aliases_are_not_expanded() -> None:
    levels = "".join(f"x{n}: &a{n} [*a{n - 1}, *a{n - 1}]\n" for n in range(1, 30))
    source = f"---\nx0: &a0 [*a0]\n{levels}tags: *a29\n---"
    (row,) = read(("Aliases.md", source.encode())).rows
    assert row.issues == ("Tag",)
    assert "x29: &a29 [*a28, *a28]" in str(row.cells["Nhận xét"])


def test_an_unknown_alias_keeps_its_own_spelling() -> None:
    (row,) = read(("a.md", b"---\nfirst: &a [one, two]\nsecond: *a\n---"), notes=True).rows
    assert row.cells["Nội dung"] == "---\nfirst: &a [one, two]\nsecond: *a\n---"


def test_a_flat_alias_list_cannot_amplify_text_past_the_import_limit() -> None:
    data = b"---\nsource: &a " + b"x" * 10_000 + b"\ntags: [" + b"*a, " * 250 + b"]\n---"
    (row,) = read(("a.md", data)).rows
    assert row.issues == ("Tag",)


def test_deeply_nested_frontmatter_is_a_file_problem() -> None:
    data = b"---\nx: " + b"[" * 1200 + b"]" * 1200 + b"\n---"
    (row,) = read(("nested.md", data)).rows
    assert row.problems == (
        "Frontmatter: lỗi cú pháp ở dòng 2 của file. Mỗi dòng ghi “Cột: giá trị”.",
    )


def test_files_sort_in_vietnamese_order_and_keep_their_labels() -> None:
    files = [("E.md", b""), ("Đ.md", b""), ("D.md", b""), ("Ă.md", b""), ("A.md", b"")]
    assert [(row.number, row.label, row.reference) for row in read(*files).rows] == [
        (1, "A.md", "file “A.md”"),
        (2, "Ă.md", "file “Ă.md”"),
        (3, "D.md", "file “D.md”"),
        (4, "Đ.md", "file “Đ.md”"),
        (5, "E.md", "file “E.md”"),
    ]


@pytest.mark.parametrize(
    "files",
    [(("a.md", b""),) * 1001, (("a.md", b"x" * 1048576), ("b.md", b"x" * 1048577))],
)
def test_batch_limits_apply_before_reading_any_file(files: tuple[tuple[str, bytes], ...]) -> None:
    with pytest.raises(parse.FileError, match=r"tối đa 2 MB và 1\.000 file") as caught:
        read(*files)
    assert str(caught.value) == TOO_LARGE


def test_normal_notes_with_a_table_or_inline_export_phrase_are_accepted() -> None:
    with_table = "# Bảng ghi chép\n\n| Cột 1 | Cột 2 |\n|:---|:---|\n| A | B |\n"
    inline_mention = (
        "# Nhật ký\n\n"
        "Trong ví dụ, dòng Xuất lúc 2026-11-26 14:05 (giờ Việt Nam) · 3 mục · chỉ mục công khai "
        "chỉ nằm trong một câu bình thường.\n"
    )
    rows = read(("a.md", with_table.encode()), ("b.md", inline_mention.encode()), notes=True).rows
    assert [row.problems for row in rows] == [(), ()]
    assert [row.cells["Tên"] for row in rows] == ["Bảng ghi chép", "Nhật ký"]


def test_export_with_frontmatter_or_leading_line_is_refused_while_good_file_is_checked() -> None:
    summary = "Xuất lúc 2026-11-26 14:05 (giờ Việt Nam) · 0 mục · chỉ mục công khai"
    with_frontmatter = f"---\nTag: Cổ Trang\n---\n# Ghi chú\n\n{summary}\n\nKhông có mục nào.\n"
    with_prefix = f"Ghi chú đầu trang\n\n{summary}\n\nKhông có mục nào.\n"
    rows = read(
        ("a.md", with_frontmatter.encode()),
        ("b.md", with_prefix.encode()),
        ("c.md", "# Bài bình thường\n\nNội dung.".encode()),
        notes=True,
    ).rows
    assert rows[0].problems == (OWN_EXPORT,)
    assert rows[0].cells == {}
    assert rows[1].problems == (OWN_EXPORT,)
    assert rows[1].cells == {}
    assert rows[2].problems == ()
    assert rows[2].cells == {"Tên": "Bài bình thường", "Nội dung": "Nội dung."}
