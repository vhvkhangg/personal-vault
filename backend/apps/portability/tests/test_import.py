"""CSV and JSON previews and transactional writes through production services."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from inspect import signature
from typing import Any
from uuid import UUID

import pytest
from pytest_django.fixtures import DjangoAssertNumQueries

from apps.fiction.imports import IMPORTER as FICTION_IMPORTER
from apps.fiction.imports import FictionValues
from apps.fiction.models import Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.film.models import Film, FilmFormat, FilmStyle
from apps.film.tests.factories import make_film
from apps.knowledge.models import Note
from apps.knowledge.tests.factories import make_note
from apps.people import services as people
from apps.people.models import Credit, Person, PersonRole
from apps.people.tests.factories import make_person
from apps.portability import selectors as portability_reads
from apps.portability import services as portability_services
from apps.portability.importers import IMPORTERS, ImportContext, Registry
from apps.portability.markdown import CANNOT_BE_NSFW
from apps.portability.parse import FileError, FileKind, Upload, UploadFile
from apps.portability.selectors import Preview, RowStatus, preview_import
from apps.portability.services import (
    ImportHasErrors,
    ImportResult,
    NothingChosen,
    PreviewChanged,
    RowWriteFailed,
    run_import,
)
from apps.vault import selectors as reads
from apps.vault import services as vault
from apps.vault.models import Entry, EntryName, NameLanguage, RunStatus, SyncChange, Tag, WorkRun
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind
from tests.helpers import FakeClock

pytestmark = pytest.mark.django_db
PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE


def json_file(*rows: dict[str, Any]) -> bytes:
    return json.dumps(rows, ensure_ascii=False).encode()


def preview(
    data: bytes, *, module: str = "fiction", file_kind: FileKind = FileKind.JSON
) -> Preview:
    return preview_import(
        module, mode=PRIVATE, upload=Upload(file_kind, (UploadFile("test", data),))
    )


def write(
    data: bytes,
    *,
    chosen: set[int],
    module: str = "fiction",
    fingerprint: str = "",
) -> ImportResult:
    return run_import(
        module,
        mode=PRIVATE,
        now=T0,
        upload=Upload(FileKind.JSON, (UploadFile("test", data),)),
        chosen=chosen,
        fingerprint=fingerprint or preview(data, module=module).fingerprint,
    )


def messages(data: bytes, *, module: str = "fiction") -> list[str]:
    return [error.message for row in preview(data, module=module).rows for error in row.errors]


@pytest.mark.parametrize(
    ("data", "file_kind", "expected"),
    [
        ("Tên,TÊN\nA,B", FileKind.CSV, "Cột “TÊN” có hai lần."),
        ('[{"Tên":"A","Tên":"B"}]', FileKind.JSON, "Cột “Tên” có hai lần."),
        ("Năm\n2015", FileKind.CSV, "File cần có cột Tên."),
        ('[{"Năm":2015}]', FileKind.JSON, "File cần có cột Tên."),
    ],
)
def test_bad_headings_refuse_the_file(data: str, file_kind: FileKind, expected: str) -> None:
    with pytest.raises(FileError) as caught:
        preview(data.encode(), file_kind=file_kind)
    assert caught.value.message == expected


def test_unknown_heading_lists_the_template_columns() -> None:
    expected_tail = (
        "không có trong mẫu Phim. Các cột: Tên, Tên khác, Định dạng, Hình thức, "
        "Quốc gia, Ngôn ngữ gốc, Năm, Phát hành, Trạng thái, Đạo diễn, "
        "Diễn viên, Người tham gia khác, Chuyển thể từ, Tag, Điểm, Yêu thích, NSFW, Nhận xét."
    )
    for heading in ("Tập", "Tiến độ", "Lần xem"):
        for data, file_kind in (
            (json_file({"Tên": "Thử", heading: "x"}), FileKind.JSON),
            (f"Tên,{heading}\nThử,x".encode(), FileKind.CSV),
        ):
            with pytest.raises(FileError) as caught:
                preview(data, module="film", file_kind=file_kind)
            assert caught.value.message == f"Cột “{heading}” {expected_tail}"


def test_film_markdown_keeps_removed_progress_and_runs_as_unknown_keys() -> None:
    md = ("---\nTiến độ: S1E3\nLần xem: 2024\n---\n# Phim MD\n\nNhận xét gốc.\n").encode()
    upload = Upload(FileKind.MARKDOWN, (UploadFile("phim.md", md),))
    seen = preview_import("film", mode=PRIVATE, upload=upload)
    assert seen.error_count == 0
    result = run_import(
        "film", mode=PRIVATE, now=T0, upload=upload, chosen={1}, fingerprint=seen.fingerprint
    )
    assert result.written == 1
    film = Film.objects.get()
    assert film.review == "Nhận xét gốc.\n\nThông tin khác từ file:\nTiến độ: S1E3\nLần xem: 2024"
    assert not WorkRun.objects.exists()


@pytest.mark.parametrize("module", [importer.module for importer in IMPORTERS.all()])
def test_only_the_three_modules_that_can_be_nsfw_take_that_column(module: str) -> None:
    headings = [column.heading for column in IMPORTERS.get(module).columns]
    assert ("NSFW" in headings) is (module in {"fiction", "film", "people"})
    # A file exported before the mark was the only rule had this column: unknown now.
    old = "Riêng tư"
    refused = {old} if "NSFW" in headings else {old, "NSFW"}
    for heading in refused:
        for data, file_kind in (
            (json_file({"Tên": "Thử", heading: True}), FileKind.JSON),
            (f"Tên,{heading}\nThử,✓".encode(), FileKind.CSV),
        ):
            with pytest.raises(FileError) as caught:
                preview(data, module=module, file_kind=file_kind)
            assert caught.value.message.startswith(f"Cột “{heading}” không có trong mẫu ")


def import_markdown(frontmatter: str, *, module: str) -> ImportResult:
    data = f"---\n{frontmatter}\n---\n# Mục CANARY-PRIVATE\n\nNội dung CANARY-PRIVATE."
    upload = Upload(FileKind.MARKDOWN, (UploadFile("thử.md", data.encode()),))
    seen = preview_import(module, mode=PRIVATE, upload=upload)
    return run_import(
        module, mode=PRIVATE, now=T0, upload=upload, chosen={1}, fingerprint=seen.fingerprint
    )


@pytest.mark.parametrize(
    "line", ["NSFW: true", "nsfw: ✓", "Nsfw: có", "NSFW: maybe", "NSFW: [true]", "NSFW: !x true"]
)
def test_a_markdown_note_marked_nsfw_is_refused_and_nothing_is_written(line: str) -> None:
    before = SyncChange.objects.count()
    with pytest.raises(ImportHasErrors) as caught:
        import_markdown(line, module="notes")
    assert [error.message for error in caught.value.preview.rows[0].errors] == [
        "NSFW: loại mục này không đánh dấu NSFW được. Bỏ dòng NSFW trong file nếu muốn nhập "
        "như mục thường."
    ]
    assert not Note.objects.exists()
    assert SyncChange.objects.count() == before


@pytest.mark.parametrize(
    "line", ["NSFW:", "NSFW: false", "nsfw: không", "NSFW: no", "NSFW: 0", 'NSFW: ""']
)
def test_a_markdown_note_that_says_it_is_not_nsfw_keeps_the_line_as_text(line: str) -> None:
    import_markdown(line, module="notes")
    assert Note.objects.get().body == f"---\n{line}\n---\n\nNội dung CANARY-PRIVATE."


@pytest.mark.parametrize(("module", "model"), [("fiction", Fiction), ("film", Film)])
@pytest.mark.parametrize(("value", "nsfw"), [("true", True), ("false", False)])
def test_a_markdown_work_uses_its_nsfw_column(
    module: str, model: type[Fiction | Film], value: str, nsfw: bool
) -> None:
    required = "Định dạng: Phim lẻ\nHình thức: Người đóng\n" if module == "film" else ""
    import_markdown(f"{required}NSFW: {value}", module=module)
    work = model.objects.get()
    assert (work.nsfw, work.review) == (nsfw, "Nội dung CANARY-PRIVATE.")


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        ("title;tags\nThử;Cổ Trang", FileKind.CSV),
        ('[{"title":"Thử","tags":["Cổ Trang"]}]', FileKind.JSON),
    ],
)
def test_alias_headings_are_accepted_in_csv_and_json(data: str, kind: FileKind) -> None:
    (row,) = preview(data.encode(), file_kind=kind).rows
    assert row.name == "Thử"
    assert row.status == RowStatus.NEW


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        ("Tên,title\nThử,Khác", FileKind.CSV),
        ('[{"Tên":"Thử","title":"Khác"}]', FileKind.JSON),
    ],
)
def test_alias_cannot_repeat_a_heading(data: str, kind: FileKind) -> None:
    with pytest.raises(FileError, match=r"Cột “title” có hai lần\."):
        preview(data.encode(), file_kind=kind)


def test_reference_lookup_requires_a_caller_owned_cache() -> None:
    with pytest.raises(TypeError, match="cache"):
        signature(reads.find_reference).bind(reads.ReferenceList.COUNTRY, "VN", mode=PRIVATE)


@pytest.mark.parametrize("extra_heading", ["", "   "])
def test_csv_ignores_a_blank_heading_with_empty_cells(extra_heading: str) -> None:
    data = f"Tên,{extra_heading},Nhận xét,\nA, ,Thử,\nB,,Khác\n".encode()
    shown = preview(data, file_kind=FileKind.CSV)
    assert [row.status for row in shown.rows] == [RowStatus.NEW, RowStatus.NEW]


def test_csv_reports_a_filled_cell_under_a_blank_heading_as_a_row_error() -> None:
    data = b"T\xc3\xaan,\nA,\nB,extra\n"
    shown = preview(data, file_kind=FileKind.CSV)
    assert shown.rows[0].status is RowStatus.NEW
    assert [error.message for error in shown.rows[1].errors] == ["Dòng có nhiều ô hơn số cột."]


def test_rows_report_all_errors_including_bad_types_and_whole_numbers() -> None:
    data = json_file(
        {
            "Tên": "",
            "Tên khác": ["?", "x" * 501],
            "Năm": "20l5",
            "Điểm": 11,
            "Số chương": "-1",
            "Tiến độ": "A" * 51,
            "Định dạng": "Manga",
            "Trạng thái": "Đã xem",
            "Yêu thích": "yes",
            "Nhận xét": ["A"],
            "Quốc gia": "??",
        }
    )
    assert set(messages(data)) == {
        "Tên: không được để trống.",
        "Tên khác: tên cần có chữ hoặc số, tối đa 500 ký tự.",
        "Năm: cần là số nguyên từ 1000 đến 2100 (đang là “20l5”).",
        "Điểm: cần là số nguyên từ 1 đến 10 (đang là “11”).",
        "Số chương: cần là số nguyên từ 0 đến 20000 (đang là “-1”).",
        f"Tiến độ: ghi như 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2 (đang là “{'A' * 51}”).",
        "Định dạng: “Manga” không có trong danh sách: Truyện chữ, Truyện tranh, Khác.",
        "Trạng thái: “Đã xem” không có trong danh sách: "
        "Muốn đọc, Đang đọc, Đã đọc, Tạm dừng, Bỏ dở.",
        "Yêu thích: ghi ✓ nếu có, để trống nếu không (đang là “yes”).",
        "Nhận xét: cần chữ, số hoặc danh sách chữ.",
        "Quốc gia: không tìm thấy “??” trong danh sách.",
    }
    assert preview("Tên\nA,B".encode(), file_kind=FileKind.CSV).rows[0].errors[0].message == (
        "Dòng có nhiều ô hơn số cột."
    )


def test_tags_resolve_groups_and_refuse_unavailable_or_incompatible_tags() -> None:
    profile = vault.create_group(mode=PRIVATE, name="CANARY-PRIVATE Hồ sơ")
    first = Tag.objects.get(group__normalized="kết thúc", normalized="he")
    hidden = vault.create_tag(profile.pk, mode=PRIVATE, name="HE")
    movie = make_film("Phim CANARY-PRIVATE", nsfw=True)
    vault.tag_entry(movie.pk, hidden.pk, mode=PRIVATE, now=T0)  # only there: hidden in PUBLIC
    data = json_file(
        {"Tên": "A", "Tag": "he; Võ Hiệp, Gì đó: BE"},
        {"Tên": "B", "Tag": ["Kết thúc: HE", "BE"]},
    )
    assert set(messages(data)) == {
        "Tag: “he” có ở nhiều nhóm (Kết thúc, CANARY-PRIVATE Hồ sơ); ghi “Nhóm: he”.",
        "Tag: “Võ Hiệp” chưa có. Tạo tag trong admin (Tag, chọn nhóm) rồi tải file lên lại.",
        "Tag: không có nhóm “Gì đó”.",
        "Tag: nhóm “Kết thúc” chỉ chọn một tag.",
    }
    valid = json_file({"Tên": "C", "Tag": "kết THÚC: he, Kết thúc: HE"})
    write(valid, chosen={1})
    assert list(reads.list_entry_tags(Fiction.objects.get().pk, mode=PRIVATE)) == [first]
    assert reads.find_tags("he", mode=PrivacyMode.PUBLIC) == [first]
    unknown_mode: Any = object()
    assert reads.find_tags("he", mode=unknown_mode) == [first]


@pytest.mark.parametrize(("given", "code"), [("trung QUỐC", "CN"), ("cHiNa", "CN"), ("cn", "CN")])
def test_references_use_vietnamese_english_or_code(given: str, code: str) -> None:
    data = json_file({"Tên": "Thử", "Quốc gia": given})
    write(data, chosen={1})
    country = Fiction.objects.get().country
    assert country is not None
    assert country.code == code


def test_each_preview_reads_each_reference_list_once(
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    data = json_file(
        {"Tên": "A", "Quốc gia": "CN", "Ngôn ngữ gốc": "en"},
        {"Tên": "B", "Quốc gia": "China", "Ngôn ngữ gốc": "English"},
    )
    for _ in range(2):
        with django_assert_max_num_queries(20) as queries:
            shown = preview(data)
        assert not shown.error_count
        assert (
            sum('FROM "vault_country"' in query["sql"] for query in queries.captured_queries) == 1
        )
        assert (
            sum('FROM "vault_language"' in query["sql"] for query in queries.captured_queries) == 1
        )


def test_preview_classifies_rows_and_lists_primary_names_with_trash_state() -> None:
    existing = make_fiction("Tên chính CANARY-PRIVATE", nsfw=True)
    vault.add_name(
        existing.pk,
        mode=PRIVATE,
        text="Bí danh",
        language=NameLanguage.OTHER,
        primary=False,
        now=T0,
    )
    vault.trash_entry(existing.pk, mode=PRIVATE, now=T0)
    make_fiction("Rồng Đỏ")
    data = json_file(
        {"Tên": "Mặt trăng"},
        {"Tên": "Bí danh"},
        {"Tên": "Rồng Xanh"},
        {"Tên": "?"},
    )
    shown = preview(data)
    assert [(row.status, row.ticked) for row in shown.rows] == [
        (RowStatus.NEW, True),
        (RowStatus.EXISTS, False),
        (RowStatus.SIMILAR, True),
        (RowStatus.ERROR, False),
    ]
    assert shown.summary == "1 dòng mới · 1 đã có · 1 có thể trùng · 1 lỗi."
    assert shown.rows[1].matches[0].name == "Tên chính CANARY-PRIVATE"
    assert shown.rows[1].matches[0].in_trash
    assert shown.rows[1].matches[0].entry_id == existing.pk
    assert shown.fingerprint == preview(data).fingerprint
    make_fiction("Mặt trăng")
    assert shown.fingerprint != preview(data).fingerprint


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        ("Tên,Tên khác\nMột,Hai\nHAI,Ba", FileKind.CSV, "Tên: trùng với dòng 2."),
        (
            '[{"Tên":"Một"},{"Tên":"Hai","Tên khác":["Một"]}]',
            FileKind.JSON,
            "Tên: trùng với mục 1.",
        ),
    ],
)
def test_same_name_in_an_earlier_row(
    text: str,
    kind: FileKind,
    expected: str,
) -> None:
    assert preview(text.encode(), file_kind=kind).rows[1].errors[0].message == expected


NEEDS_PIN = "Mục NSFW: nhập PIN để nhập."


def public_preview(
    data: bytes, *, module: str = "fiction", file_kind: FileKind = FileKind.JSON
) -> Preview:
    upload = Upload(file_kind, (UploadFile("test", data),))
    return preview_import(module, mode=PUBLIC, upload=upload)


def public_write(data: bytes, *, chosen: set[int], module: str = "fiction") -> ImportResult:
    return run_import(
        module,
        mode=PUBLIC,
        now=T0,
        upload=Upload(FileKind.JSON, (UploadFile("test", data),)),
        chosen=chosen,
        fingerprint=public_preview(data, module=module).fingerprint,
    )


@pytest.mark.parametrize("module", ["fiction", "film", "notes"])
def test_a_file_of_normal_rows_goes_in_without_the_pin(module: str) -> None:
    row: dict[str, Any] = {"Tên": "Mục thường", "Tag": "HE"}
    if module == "fiction":
        row |= {"Tác giả": "Người mới", "NSFW": "không"}
    data = json_file(row, {"Tên": "Mục thứ hai"})
    assert public_write(data, chosen={1, 2}, module=module).written == 2
    assert not Entry.objects.filter(nsfw=True).exists()


@pytest.mark.parametrize("value", ["✓", True, "maybe", ["✓"], {"x": 1}])
def test_an_nsfw_row_without_the_pin_shows_only_its_label(value: Any) -> None:
    """Anything but a clear "no" hides the row: a mark the app cannot read may mean yes."""
    hidden = {
        "Tên": "Sách CANARY-PRIVATE", "Tác giả": "Người CANARY-PRIVATE", "Năm": "20l5",
        "NSFW": value,
    }  # fmt: skip
    make_fiction("Sách CANARY-PRIVATE")  # even a normal entry of that name is no match
    # A later normal row with the same name must not point at the hidden one.
    data = json_file({"Tên": "Truyện thường"}, hidden, {"Tên": "Sách CANARY-PRIVATE hai"},
                     {"Tên": "Người CANARY-PRIVATE"})  # fmt: skip
    seen = public_preview(data)
    row = seen.rows[1]
    assert (row.label, row.name, row.matches, row.ticked) == ("Mục 2", "", [], False)
    assert row.status is RowStatus.ERROR
    assert [error.message for error in row.errors] == [NEEDS_PIN]
    assert (seen.nsfw_count, seen.error_count) == (1, 1)
    assert seen.people == {}
    before = SyncChange.objects.count()
    with pytest.raises(ImportHasErrors):
        public_write(data, chosen={1})
    assert SyncChange.objects.count() == before


def test_a_normal_row_named_like_an_nsfw_row_says_nothing_without_the_pin() -> None:
    data = json_file({"Tên": "Trùng tên", "NSFW": "✓"}, {"Tên": "Trùng tên"})
    assert public_preview(data).rows[1].errors == []
    assert messages(data) == ["Tên: trùng với mục 1."]


def test_a_note_that_says_nsfw_hides_its_name_without_the_pin() -> None:
    data = b"---\nNSFW: true\n---\n# CANARY-PRIVATE\n\nCANARY-PRIVATE"
    seen = public_preview(data, module="notes", file_kind=FileKind.MARKDOWN)
    [row] = seen.rows
    assert (row.name, row.matches) == ("", [])
    assert [error.message for error in row.errors] == [CANNOT_BE_NSFW]
    assert seen.nsfw_count == 0  # the PIN does not help: the kind cannot have the mark


def test_a_refused_markdown_file_is_named_by_its_number() -> None:
    """The file name is the title, so it is no label for a row that may be NSFW."""
    files = (  # in the order the reader puts them: by name
        UploadFile("CANARY-PRIVATE 1.md", b"---\nNSFW: true\n---\nx"),
        UploadFile("CANARY-PRIVATE 2.md", b"---\nNSFW: maybe\n---\nx"),
        UploadFile("Truyện thường.md", b"---\nNSFW: false\n---\nx"),
    )
    upload = Upload(FileKind.MARKDOWN, files)
    rows = preview_import("fiction", mode=PUBLIC, upload=upload).rows
    assert [(row.label, row.name) for row in rows] == [
        ("File 1", ""), ("File 2", ""), ("Truyện thường.md", "Truyện thường"),
    ]  # fmt: skip
    with_pin = preview_import("fiction", mode=PRIVATE, upload=upload).rows
    assert [row.label for row in with_pin] == [file.name for file in files]


@pytest.mark.parametrize(
    ("kind", "data", "label", "problem"),
    [
        (
            FileKind.MARKDOWN,
            "---\nNSFW: false\nNSFW: true\n---\n# Sách CANARY-PRIVATE",
            "File 1",
            "Frontmatter: “NSFW” có hai lần. Nhập PIN để xem tên file.",
        ),
        (
            FileKind.CSV,  # the name has a comma and no quotes: the mark slid out of its column
            "Tên,NSFW\nSách CANARY-PRIVATE, tập một,có",
            "Dòng 2",
            NEEDS_PIN,
        ),
        (
            FileKind.CSV,  # here the cell in its place reads as a clear "no"
            "Tên,NSFW,Điểm\nCANARY-PRIVATE,0,8,có",
            "Dòng 2",
            "Dòng có nhiều ô hơn số cột.",
        ),
    ],
)
def test_a_row_the_reader_could_not_lay_out_shows_only_its_problems_without_the_pin(
    kind: FileKind, data: str, label: str, problem: str
) -> None:
    make_fiction("Sách CANARY-PRIVATE")  # a match would show the name, a normal entry's too
    file = UploadFile("CANARY-PRIVATE.md", data.encode())
    seen = preview_import("fiction", mode=PUBLIC, upload=Upload(kind, (file,)))
    [row] = seen.rows
    assert (row.label, row.name, row.matches, row.note) == (label, "", [], "")
    assert row.status is RowStatus.ERROR
    assert [error.message for error in row.errors] == [problem]
    [with_pin] = preview_import("fiction", mode=PRIVATE, upload=Upload(kind, (file,))).rows
    assert "CANARY-PRIVATE" in with_pin.name


def test_a_match_with_a_hidden_entry_is_only_a_fixed_text() -> None:
    make_fiction("Kiếm Mộng Giang Hồ CANARY-PRIVATE", nsfw=True)
    make_film("Phim khác loại CANARY-PRIVATE", nsfw=True)
    data = json_file(
        {"Tên": "Kiếm Mộng Giang Hồ CANARY-PRIVATE"},
        {"Tên": "Kiếm Mộng Giang Hồ"},
        {"Tên": "Phim khác loại"},  # another kind is no duplicate, as with the PIN
    )
    exact, similar, other = public_preview(data).rows
    assert (exact.status_label, exact.note, exact.ticked, exact.matches) == (
        "Đã có", "Đã có trong mục NSFW", False, [],
    )  # fmt: skip
    assert (similar.status_label, similar.note, similar.ticked, similar.matches) == (
        "Có thể trùng", "Có thể trùng với một mục NSFW", True, [],
    )  # fmt: skip
    assert (other.status, other.note) == (RowStatus.NEW, "")
    assert [row.status for row in preview(data).rows] == [
        RowStatus.EXISTS, RowStatus.SIMILAR, RowStatus.NEW,
    ]  # fmt: skip
    assert {row.note for row in preview(data).rows} == {""}


def test_a_person_only_hidden_people_match_is_a_new_one_without_the_pin() -> None:
    hidden = make_person("Lâm Vân", nsfw=True)
    data = json_file({"Tên": "Truyện thường", "Tác giả": "Lâm Vân"})
    assert public_write(data, chosen={1}).written == 1
    credit = Credit.objects.get()
    assert credit.person_id != hidden.pk
    assert credit.person.nsfw is False


def test_the_pin_ending_before_the_click_writes_nothing() -> None:
    data = json_file({"Tên": "Truyện thường"}, {"Tên": "Sách CANARY-PRIVATE", "NSFW": "✓"})
    with_pin = preview(data)
    assert with_pin.nsfw_count == 0
    with pytest.raises(PreviewChanged) as refused:
        run_import(
            "fiction", mode=PUBLIC, now=T0, chosen={1, 2}, fingerprint=with_pin.fingerprint,
            upload=Upload(FileKind.JSON, (UploadFile("test", data),)),
        )  # fmt: skip
    assert [row.name for row in refused.value.preview.rows] == ["Truyện thường", ""]
    assert not Fiction.objects.exists()
    assert write(data, chosen={1, 2}).written == 2


def test_people_can_match_once_be_ambiguous_or_have_the_wrong_role() -> None:
    for text in ("Một người", "Một người", "Người duy nhất"):
        people.create_person(
            mode=PRIVATE,
            now=T0,
            names=[vault.NewName(text, NameLanguage.OTHER)],
            role=PersonRole.CREATOR,
        )
    invalid = json_file({"Tên": "Sách", "Tác giả": "Một người; Ai (Đạo diễn)"})
    assert messages(invalid) == [
        "Tác giả: có 2 người tên “Một người”. Bỏ tên này khỏi file rồi gắn người sau khi nhập.",
        "Tác giả: vai trò “Đạo diễn” không dùng ở đây; dùng: Tác giả, Họa sĩ, Khác.",
    ]
    write(json_file({"Tên": "Sách", "Tác giả": "người DUY NHẤT"}), chosen={1})
    assert Person.objects.count() == 3
    assert Credit.objects.get().role == "author"


def test_film_links_live_stories_and_writes_ordered_credits() -> None:
    story = make_fiction("Truyện nguồn")
    gone = make_fiction("Truyện cũ")
    vault.trash_entry(gone.pk, mode=PRIVATE, now=T0)
    make_fiction("Truyện trùng")
    make_fiction("Truyện trùng")
    assert messages(
        json_file(
            {"Tên": "A", "Chuyển thể từ": "Truyện cũ"},
            {"Tên": "B", "Chuyển thể từ": "Truyện trùng"},
        ),
        module="film",
    ) == [
        "Chuyển thể từ: không có truyện tên “Truyện cũ”.",
        "Chuyển thể từ: có 2 truyện tên “Truyện trùng”. Để trống rồi gắn sau khi nhập.",
    ]
    data = json_file(
        {
            "Tên": "Phim thử",
            "Đạo diễn": "Người A",
            "Diễn viên": ["Người B (vai C)", "Người D"],
            "Người tham gia khác": "Người E (Biên kịch)",
            "Chuyển thể từ": " TRUYỆN nguồn ",
            "Trạng thái": "Đã xem",
        }
    )
    write(data, chosen={1}, module="film")
    film = Film.objects.get()
    assert (film.format, film.style, film.adapted_from_id, film.status) == (
        FilmFormat.OTHER,
        FilmStyle.OTHER,
        story.pk,
        "done",
    )
    assert list(Credit.objects.order_by("position").values_list("role", "character")) == [
        ("director", ""),
        ("actor", "C"),
        ("actor", ""),
        ("screenwriter", ""),
    ]


@pytest.mark.parametrize("value", ["Người A", "Người A ()"])
def test_other_film_credit_without_role_explains_the_expected_format(value: str) -> None:
    assert messages(
        json_file({"Tên": "Phim thử", "Người tham gia khác": value}),
        module="film",
    ) == [
        "Người tham gia khác: ghi vai trò trong ngoặc, ví dụ “Đỗ An (Biên kịch)”; "
        "dùng: Đạo diễn, Biên kịch, Diễn viên, Khác."
    ]


def test_film_role_name_over_the_limit_has_a_specific_error() -> None:
    near_limit = "A" * 100
    assert (
        messages(
            json_file({"Tên": "Phim thử", "Diễn viên": f"Người A (vai {near_limit})"}),
            module="film",
        )
        == []
    )
    assert messages(
        json_file({"Tên": "Phim thử", "Diễn viên": f"Người A (vai {near_limit}A)"}),
        module="film",
    ) == ["Diễn viên: tên vai tối đa 100 ký tự."]


def test_writes_only_chosen_rows_in_file_order_and_reuses_an_nsfw_new_person() -> None:
    tag = Tag.objects.get(normalized="cổ trang")
    data = json_file(
        {"Tên": "Bỏ qua", "Tác giả": "Cây CANARY-PRIVATE", "NSFW": True},
        {
            "  TÊN  ": "Một CANARY-PRIVATE",
            "Tên khác": "  Một khác; Một nữa ",
            "NSFW": True,
            "Tác giả": "Cây CANARY-PRIVATE",
            "Tag": tag.name,
            "Điểm": 9,
            "Yêu thích": "✓",
            "Năm": 2015,
            "Ngôn ngữ gốc": "en",
            "Số chương": 1200,
            "Trạng thái": "đã ĐỌC",
            "Phát hành": "Hoàn thành",
            "Tiến độ": "Extra 2",
            "Nhận xét": "A\nB",
        },
        {"Tên": "Một phim", "Tác giả": "cây CANARY-PRIVATE"},
        {"Tên": "Ba CANARY-PRIVATE", "NSFW": "x"},
    )
    before = SyncChange.objects.count()
    result = write(data, chosen={4, 2, 3})
    assert result.message == "Đã nhập 3 truyện, bỏ qua 1 dòng."
    assert (result.written, result.skipped) == (3, 1)
    first, second, third = Fiction.objects.order_by("id")
    assert [n.text for n in reads.list_names(first.pk, mode=PRIVATE)] == [
        "Một CANARY-PRIVATE",
        "Một khác",
        "Một nữa",
    ]
    assert not EntryName.objects.filter(entry=first).exclude(language=NameLanguage.OTHER).exists()
    assert (first.format, first.status, first.release_status, first.progress_place) == (
        FictionFormat.OTHER,
        "done",
        "completed",
        Place(0, PlaceKind.EXTRA, Decimal("2")),
    )
    assert first.original_language is not None
    assert (first.year, first.chapter_count, first.original_language.code) == (2015, 1200, "en")
    assert (first.rating, first.favorite, first.review, first.nsfw) == (9, True, "A\nB", True)
    assert reads.list_entry_tags(first.pk, mode=PRIVATE) == [tag]
    assert (second.nsfw, third.nsfw) == (False, True)
    assert (
        reads.find_live_entries(
            "Ba CANARY-PRIVATE", kind="fiction.fiction", mode=PrivacyMode.PUBLIC
        )
        == []
    )
    person = Person.objects.get()
    assert person.role == PersonRole.CREATOR
    assert person.nsfw  # typed first on an NSFW work
    assert Credit.objects.filter(person=person, work__in=[first, second]).count() == 2
    assert (
        reads.find_live_entries(
            "cây CANARY-PRIVATE",
            kind="people.person",
            mode=PrivacyMode.PUBLIC,
        )
        == []
    )
    assert SyncChange.objects.count() > before + 3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("15", Place(0, PlaceKind.CHAPTER, Decimal("15"))),
        ("15.5", Place(0, PlaceKind.CHAPTER, Decimal("15.5"))),
        ("Chương 15", Place(0, PlaceKind.CHAPTER, Decimal("15"))),
        ("Ngoại truyện 2", Place(0, PlaceKind.EXTRA, Decimal("2"))),
        ("Extra 2", Place(0, PlaceKind.EXTRA, Decimal("2"))),
        ("Quyển 3 chương 2", Place(3, PlaceKind.CHAPTER, Decimal("2"))),
        ("Quyển 3, 2", Place(3, PlaceKind.CHAPTER, Decimal("2"))),
        ("Quyển 3, ngoại truyện 1", Place(3, PlaceKind.EXTRA, Decimal("1"))),
    ],
)
def test_fiction_import_accepts_every_progress_form(text: str, expected: Place) -> None:
    data = json_file({"Tên": f"Truyện {text}", "Tiến độ": text})
    write(data, chosen={1})
    assert Fiction.objects.get().progress_place == expected


def test_fiction_import_refuses_unreadable_progress_and_count_over_20000() -> None:
    data = json_file({"Tên": "Lỗi", "Tiến độ": "abc", "Số chương": 20001})
    assert set(messages(data)) == {
        "Tiến độ: ghi như 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2 (đang là “abc”).",
        "Số chương: cần là số nguyên từ 0 đến 20000 (đang là “20001”).",
    }


def test_even_an_unticked_error_blocks_all_writes() -> None:
    data = json_file({"Tên": "A"}, {"Tên": "B", "Điểm": 11})
    with pytest.raises(ImportHasErrors):
        write(data, chosen={1})
    assert Fiction.objects.count() == 0


def test_changed_preview_does_not_write_until_acknowledged() -> None:
    data = json_file({"Tên": "A"}, {"Tên": "B"})
    initial = preview(data)
    manual = make_fiction("A")
    with pytest.raises(PreviewChanged) as caught:
        write(data, chosen={1, 2}, fingerprint=initial.fingerprint)
    assert not caught.value.preview.rows[0].ticked
    assert list(Fiction.objects.all()) == [manual]
    result = write(data, chosen={2}, fingerprint=caught.value.preview.fingerprint)
    assert result.message == "Đã nhập 1 truyện, bỏ qua 1 dòng."


def test_nothing_chosen_including_ids_from_outside_the_file() -> None:
    data = json_file({"Tên": "A"})
    with pytest.raises(NothingChosen, match=r"Chưa chọn dòng nào để nhập\."):
        write(data, chosen={99})
    assert not Fiction.objects.exists()


def _fail_second_import_row(
    values: object,
    *,
    mode: PrivacyMode,
    now: datetime,
    context: ImportContext,
) -> UUID:
    assert isinstance(values, FictionValues)
    if values.common.entry.names[0] == "B":
        raise vault.InvalidWorkValue
    return FICTION_IMPORTER.write(values, mode=mode, now=now, context=context)


def test_a_late_service_error_rolls_back_works_people_and_outbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    importer = replace(FICTION_IMPORTER, module="test-rollback", write=_fail_second_import_row)
    registry = Registry()
    registry.register(importer)
    monkeypatch.setattr(portability_reads, "IMPORTERS", registry)
    monkeypatch.setattr(portability_services, "IMPORTERS", registry)
    data = json_file({"Tên": "A", "Tác giả": "Người A"}, {"Tên": "B"})
    before = SyncChange.objects.count()
    with pytest.raises(RowWriteFailed) as caught:
        write(data, chosen={1, 2}, module=importer.module)
    assert caught.value.preview.rows[1].errors[-1].message == vault.InvalidWorkValue.public_message
    assert not Fiction.objects.exists()
    assert not Person.objects.exists()
    assert SyncChange.objects.count() == before


OWN_EXPORT_MESSAGE = (
    "File này do app xuất ra để đọc (nhiều mục trong một bảng) nên không nhập lại được. "
    "Để thêm mục, dùng mỗi mục một file .md; để chuyển dữ liệu sang máy kia, dùng đồng bộ."
)


@pytest.mark.parametrize("module", [importer.module for importer in IMPORTERS.all()])
def test_own_markdown_exports_are_refused_for_every_importer(module: str) -> None:
    empty_export = portability_reads.export_module("notes", mode=PRIVATE, now=T0, fetch_site=None)
    make_note("Ghi chú thử", body="Bình thường")
    text = portability_reads.export_module("notes", mode=PRIVATE, now=T0, fetch_site=None).text
    assert " · 1 mục\n" in text
    variants = (
        ("empty.md", empty_export.text.encode()),
        ("notes.md", text.encode()),
        # Files exported before 2026-12 say which entries they hold.
        ("old.md", text.replace(" · 1 mục\n", " · 1 mục · chỉ mục công khai\n").encode()),
        ("old-all.md", text.replace(" · 1 mục\n", " · 1 mục · gồm cả mục riêng tư\n").encode()),
        ("trailing.md", text.replace(" · 1 mục\n", " · 1 mục \t\n").encode()),
        ("frontmatter.md", f"---\nTên: Tên khác\n---\n{text}".encode()),
        ("prefixed.md", f"Dòng thêm ở đầu\n\n{text}".encode()),
    )
    for name, payload in variants:
        upload = Upload(
            FileKind.MARKDOWN,
            (
                UploadFile(name, payload),
                UploadFile("ok.md", "# Mục hợp lệ\n\nĐoạn văn.".encode()),
            ),
        )
        shown = preview_import(module, mode=PRIVATE, upload=upload)
        by_label = {row.label: row for row in shown.rows}
        bad, good = by_label[name], by_label["ok.md"]
        assert bad.status is RowStatus.ERROR
        assert not bad.ticked
        assert [error.message for error in bad.errors] == [OWN_EXPORT_MESSAGE]
        assert good.status is RowStatus.NEW
        assert good.ticked
        assert good.name == "Mục hợp lệ"
        with pytest.raises(ImportHasErrors):
            run_import(
                module,
                mode=PRIVATE,
                now=T0,
                upload=upload,
                chosen={good.number},
                fingerprint=shown.fingerprint,
            )


PREVIEW_CHANGED_MESSAGE = (
    "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện hay người mà file nhắc tới). "
    "Xem lại rồi bấm Nhập."
)


def test_confirm_refuses_when_film_source_story_swaps_between_preview_and_confirm() -> None:
    first = make_fiction("Truyện nguồn")
    other = make_fiction("Truyện khác")
    data = json_file({"Tên": "Phim chuyển thể", "Chuyển thể từ": "Truyện nguồn"})
    initial = preview(data, module="film")

    vault.rename_entry(first.pk, mode=PRIVATE, now=T0, text="Truyện đã đổi")
    vault.rename_entry(other.pk, mode=PRIVATE, now=T0, text="Truyện nguồn")

    with pytest.raises(PreviewChanged) as caught:
        write(data, chosen={1}, module="film", fingerprint=initial.fingerprint)
    assert caught.value.public_message == PREVIEW_CHANGED_MESSAGE
    assert not Film.objects.exists()

    result = write(data, chosen={1}, module="film", fingerprint=caught.value.preview.fingerprint)
    assert result.written == 1
    assert Film.objects.get().adapted_from_id == other.pk


def test_confirm_refuses_when_referenced_person_swaps_or_new_person_appears() -> None:
    first = people.create_person(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Lâm Vân", NameLanguage.OTHER)],
        role=PersonRole.CREATOR,
    )
    second = people.create_person(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Người khác", NameLanguage.OTHER)],
        role=PersonRole.CREATOR,
    )
    data = json_file({"Tên": "Truyện A", "Tác giả": "Lâm Vân"})
    initial = preview(data)

    vault.rename_entry(first.pk, mode=PRIVATE, now=T0, text="Lâm Cũ")
    vault.rename_entry(second.pk, mode=PRIVATE, now=T0, text="Lâm Vân")

    with pytest.raises(PreviewChanged) as caught:
        write(data, chosen={1}, fingerprint=initial.fingerprint)
    assert caught.value.public_message == PREVIEW_CHANGED_MESSAGE
    assert not Fiction.objects.exists()

    result = write(data, chosen={1}, fingerprint=caught.value.preview.fingerprint)
    assert result.written == 1
    assert Credit.objects.get().person_id == second.pk

    # A new person in the file who already exists by confirm time also refuses until re-confirmed.
    new_author_data = json_file({"Tên": "Truyện B", "Tác giả": "Mộc Lan"})
    initial_new = preview(new_author_data)
    created_meanwhile = people.create_person(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Mộc Lan", NameLanguage.OTHER)],
        role=PersonRole.CREATOR,
    )
    with pytest.raises(PreviewChanged) as caught_new:
        write(new_author_data, chosen={1}, fingerprint=initial_new.fingerprint)
    assert Fiction.objects.count() == 1
    assert Person.objects.count() == 3

    write(new_author_data, chosen={1}, fingerprint=caught_new.value.preview.fingerprint)
    assert Fiction.objects.count() == 2
    assert Person.objects.count() == 3
    assert Credit.objects.filter(person=created_meanwhile).count() == 1

    # Reverse: an existing person removed before confirm would silently create a new one.
    gone_data = json_file({"Tên": "Truyện C", "Tác giả": "Mộc Lan"})
    initial_gone = preview(gone_data)
    vault.trash_entry(created_meanwhile.pk, mode=PRIVATE, now=T0)
    with pytest.raises(PreviewChanged):
        write(gone_data, chosen={1}, fingerprint=initial_gone.fingerprint)
    assert Fiction.objects.count() == 2


def test_confirm_still_accepts_when_an_unrelated_story_or_person_changes() -> None:
    source_story = make_fiction("Truyện gốc")
    author = people.create_person(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Lâm Vân", NameLanguage.OTHER)],
        role=PersonRole.CREATOR,
    )
    data = json_file({"Tên": "Phim thử", "Đạo diễn": "Lâm Vân", "Chuyển thể từ": "Truyện gốc"})
    initial = preview(data, module="film")

    make_fiction("Truyện không liên quan")
    people.create_person(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Người không liên quan", NameLanguage.OTHER)],
        role=PersonRole.CREATOR,
    )

    result = write(data, chosen={1}, module="film", fingerprint=initial.fingerprint)
    assert result.written == 1
    film = Film.objects.get()
    assert film.adapted_from_id == source_story.pk
    assert Credit.objects.get(work=film).person_id == author.pk


def test_import_parses_runs_across_formats_and_writes_done_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    monkeypatch.setattr(vault, "clock", FakeClock(now))

    # CSV with ";", "→", "->" and one side empty.
    csv_data = (
        "Tên,Lần đọc\n"
        "Truyện CSV,2019; 03/2024 → 05/2024; 06/2024 -> 07/2024; 08/2024 →; → 09/2024\n"
    ).encode()
    csv_upload = Upload(FileKind.CSV, (UploadFile("stories.csv", csv_data),))
    csv_preview = preview_import("fiction", mode=PRIVATE, upload=csv_upload)
    assert csv_preview.error_count == 0
    # Unchanged preview produces the exact same fingerprint and confirms cleanly.
    assert (
        csv_preview.fingerprint
        == preview_import("fiction", mode=PRIVATE, upload=csv_upload).fingerprint
    )
    run_import(
        "fiction",
        mode=PRIVATE,
        now=now,
        upload=csv_upload,
        chosen={2},
        fingerprint=csv_preview.fingerprint,
    )
    csv_story = Fiction.objects.get()
    csv_runs = [
        (r.status, r.started_on, r.ended_on, r.note)
        for r in reads.list_runs(csv_story.pk, mode=PRIVATE)
    ]
    assert csv_runs == [
        (RunStatus.DONE, "", "2019", ""),
        (RunStatus.DONE, "2024-03", "2024-05", ""),
        (RunStatus.DONE, "2024-06", "2024-07", ""),
        (RunStatus.DONE, "2024-08", "", ""),
        (RunStatus.DONE, "", "2024-09", ""),
    ]

    # JSON list on story ("Lần đọc").
    json_data = json_file(
        {"Tên": "Truyện JSON", "Lần đọc": ["2019", "03/2024 → 05/2024", "-> 12/05/2025"]}
    )
    json_preview = preview(json_data, module="fiction")
    assert json_preview.error_count == 0
    assert json_preview.fingerprint == preview(json_data, module="fiction").fingerprint
    write(json_data, chosen={1}, module="fiction", fingerprint=json_preview.fingerprint)
    json_story = Fiction.objects.exclude(pk=csv_story.pk).get()
    assert [
        (r.status, r.started_on, r.ended_on, r.note)
        for r in reads.list_runs(json_story.pk, mode=PRIVATE)
    ] == [
        (RunStatus.DONE, "", "2019", ""),
        (RunStatus.DONE, "2024-03", "2024-05", ""),
        (RunStatus.DONE, "", "2025-05-12", ""),
    ]

    # Markdown frontmatter scalar & YAML list.
    md_scalar = "---\nLần đọc: 2019; 03/2024 → 05/2024\n---\n# Truyện MD chuỗi\n".encode()
    md_list = "---\nLần đọc:\n  - 2020\n  - 01/2025 ->\n---\n# Truyện MD danh sách\n".encode()
    md_upload = Upload(
        FileKind.MARKDOWN, (UploadFile("a.md", md_scalar), UploadFile("b.md", md_list))
    )
    md_preview = preview_import("fiction", mode=PRIVATE, upload=md_upload)
    assert md_preview.error_count == 0
    run_import(
        "fiction",
        mode=PRIVATE,
        now=now,
        upload=md_upload,
        chosen={1, 2},
        fingerprint=md_preview.fingerprint,
    )
    md_stories = {
        s.names.get(is_primary=True).text: [
            (r.status, r.started_on, r.ended_on) for r in reads.list_runs(s.pk, mode=PRIVATE)
        ]
        for s in Fiction.objects.exclude(pk__in=(csv_story.pk, json_story.pk))
    }
    assert md_stories == {
        "Truyện MD chuỗi": [(RunStatus.DONE, "", "2019"), (RunStatus.DONE, "2024-03", "2024-05")],
        "Truyện MD danh sách": [(RunStatus.DONE, "", "2020"), (RunStatus.DONE, "2025-01", "")],
    }


@pytest.mark.parametrize(
    ("module", "column", "value", "expected"),
    [
        (
            "fiction",
            "Lần đọc",
            "không phải ngày",
            "Lần đọc: không đọc được “không phải ngày”. "
            "Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay.",
        ),
        (
            "fiction",
            "Lần đọc",
            "1899",
            "Lần đọc: không đọc được “1899”. "
            "Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay.",
        ),
        (
            "fiction",
            "Lần đọc",
            "07/2026",
            "Lần đọc: không đọc được “07/2026”. "
            "Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay.",
        ),
        (
            "fiction",
            "Lần đọc",
            "→",
            "Lần đọc: không đọc được “→”. "
            "Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay.",
        ),
        (
            "fiction",
            "Lần đọc",
            "2019 → 2020 → 2021",
            "Lần đọc: không đọc được “2019 → 2020 → 2021”. "
            "Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay.",
        ),
        (
            "fiction",
            "Lần đọc",
            "2021 → 2020",
            "Lần đọc: “2021 → 2020” có ngày bắt đầu sau ngày kết thúc.",
        ),
        (
            "fiction",
            "Lần đọc",
            "06/2024 -> 05/2024",
            "Lần đọc: “06/2024 -> 05/2024” có ngày bắt đầu sau ngày kết thúc.",
        ),
        (
            "fiction",
            "Lần đọc",
            "31/02/2020",
            "Lần đọc: không đọc được “31/02/2020”. "
            "Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay.",
        ),
    ],
)
def test_import_run_errors_use_exact_spec_messages(
    monkeypatch: pytest.MonkeyPatch,
    module: str,
    column: str,
    value: str,
    expected: str,
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2026, 6, 1, 9, 0, tzinfo=UTC)))
    assert messages(json_file({"Tên": "Thử", column: value}), module=module) == [expected]
    assert not WorkRun.objects.exists()


@pytest.mark.parametrize(
    ("module", "model"),
    [("notes", Note), ("fiction", Fiction), ("film", Film)],
)
def test_confirm_refuses_when_tag_name_moves_to_another_tag_or_two_tags_swap(
    module: str, model: type[Entry]
) -> None:
    group = vault.create_group(mode=PRIVATE, name="Thể loại thử")
    tag_a = vault.create_tag(group.pk, mode=PRIVATE, name="Nhãn Một")
    tag_b = vault.create_tag(group.pk, mode=PRIVATE, name="Nhãn Hai")

    # Single row: same tag name now resolves to another tag.
    one_row = json_file({"Tên": "Mục một", "Tag": "Nhãn Một"})
    initial = preview(one_row, module=module)
    vault.rename_tag(tag_a.pk, mode=PRIVATE, name="Nhãn Cũ")
    vault.rename_tag(tag_b.pk, mode=PRIVATE, name="Nhãn Một")

    with pytest.raises(PreviewChanged) as caught:
        write(one_row, chosen={1}, module=module, fingerprint=initial.fingerprint)
    assert caught.value.public_message == PREVIEW_CHANGED_MESSAGE
    assert not model.objects.exists()

    # Two rows whose two tags swapped names (same file-wide set of tag IDs, swapped per row).
    vault.rename_tag(tag_a.pk, mode=PRIVATE, name="Nhãn Hai")
    two_rows = json_file(
        {"Tên": "Dòng một", "Tag": "Nhãn Một"},
        {"Tên": "Dòng hai", "Tag": "Nhãn Hai"},
    )
    pair_preview = preview(two_rows, module=module)
    vault.rename_tag(tag_b.pk, mode=PRIVATE, name="Tạm")
    vault.rename_tag(tag_a.pk, mode=PRIVATE, name="Nhãn Một")
    vault.rename_tag(tag_b.pk, mode=PRIVATE, name="Nhãn Hai")

    with pytest.raises(PreviewChanged) as swapped:
        write(two_rows, chosen={1, 2}, module=module, fingerprint=pair_preview.fingerprint)
    assert swapped.value.public_message == PREVIEW_CHANGED_MESSAGE
    assert not model.objects.exists()

    result = write(
        two_rows, chosen={1, 2}, module=module, fingerprint=swapped.value.preview.fingerprint
    )
    assert result.written == 2
