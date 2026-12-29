from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.reader.adapters import FileInfo, LocalFolder
from apps.reader.models import LinkStatus, Page, PageHeading, PageLink
from apps.reader.services import SourceFolderMissing, SourceNotConfigured, TooManyFiles, scan_source
from apps.reader.sources import Source

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 15, 2, 30, tzinfo=UTC)


@pytest.fixture
def source(tmp_path: Path) -> Source:
    return Source("ideaverse", "Ideaverse", tmp_path)


def test_scan_repairs_and_breaks_links_from_unchanged_pages(
    source: Source, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="apps.reader")
    main = tmp_path / "Nhân Vật.md"
    main.write_text("# Quá khứ\n", encoding="utf-8")
    (tmp_path / "Bản đồ.MD").write_text(
        "[[Nhân Vật#Quá khứ]]\n[[Thành Mây]]\n![[Sketch.canvas]]\n", encoding="utf-8"
    )
    (tmp_path / "Sketch.canvas").touch()

    first = scan_source(source, now=NOW)

    assert first.message(source.label) == (
        "Ideaverse: 2 trang (2 mới, 0 đổi, 0 bỏ đi). 1 liên kết hỏng, 0 trang có vấn đề."
    )
    assert PageHeading.objects.get().text == "Quá khứ"
    assert list(PageLink.objects.order_by("order").values_list("status", flat=True)) == [
        LinkStatus.OK,
        LinkStatus.MISSING_PAGE,
        LinkStatus.OTHER_FILE,
    ]
    assert PageLink.objects.get(order=1).target_heading == 1
    rendered = Page.objects.get(path="Bản đồ.MD").html
    assert rendered is not None
    assert 'class="missing-link"' in rendered
    assert "Tệp Sketch.canvas: mở trong Obsidian để xem." in rendered
    ids = dict(Page.objects.values_list("path", "id"))
    assert all(value.version == 7 for value in ids.values())

    main.write_text("# Thân thế\n", encoding="utf-8")
    (tmp_path / "Thành Mây.md").touch()
    second = scan_source(source, now=NOW)

    assert second.message(source.label) == (
        "Ideaverse: 3 trang (1 mới, 1 đổi, 0 bỏ đi). 1 liên kết hỏng, 0 trang có vấn đề."
    )
    assert PageHeading.objects.get().text == "Thân thế"
    assert dict(Page.objects.filter(path__in=ids).values_list("path", "id")) == ids
    assert PageLink.objects.get(order=1).status == LinkStatus.MISSING_HEADING
    assert PageLink.objects.get(order=2).target_page == Page.objects.get(path="Thành Mây.md")
    rendered = Page.objects.get(path="Bản đồ.MD").html
    assert rendered is not None
    assert f'href="{Page.objects.get(path="Thành Mây.md").pk}"' in rendered
    assert 'class="internal-link missing-heading"' in rendered
    with CaptureQueriesContext(connection) as queries:
        third = scan_source(source, now=NOW + timedelta(seconds=1))
    assert third.message(source.label) == (
        "Ideaverse: 3 trang, không có gì thay đổi. 1 liên kết hỏng, 0 trang có vấn đề."
    )
    assert not any(
        'UPDATE "reader_page" SET "html"' in query["sql"] for query in queries.captured_queries
    )
    assert any(
        record.getMessage().startswith("Reader scan source=ideaverse ") for record in caplog.records
    )
    assert not any(
        value in caplog.text for value in ("Nhân Vật", "Quá khứ", "Sketch", str(tmp_path))
    )


def test_rename_gets_a_new_id_and_deleted_page_rows_disappear(
    source: Source, tmp_path: Path
) -> None:
    old = tmp_path / "Old.md"
    old.write_text("# Header\n[[#Header]]", encoding="utf-8")
    gone = tmp_path / "Gone.md"
    gone.write_text("# Gone\n[[Old]]", encoding="utf-8")
    scan_source(source, now=NOW)
    old_ids = set(Page.objects.values_list("id", flat=True))

    gone.unlink()
    old.rename(tmp_path / "Renamed.md")
    result = scan_source(source, now=NOW)

    assert (result.new, result.changed, result.removed) == (1, 0, 2)
    assert Page.objects.get().pk not in old_ids
    assert PageHeading.objects.get().page == Page.objects.get()
    assert PageLink.objects.get().target_page == Page.objects.get()


def test_index_includes_all_visible_markdown_and_orders_paths_in_vietnamese(
    source: Source, tmp_path: Path
) -> None:
    for folder in (".git", ".agents", ".obsidian", "TEMPLATES", "DOCS", "SANDBOX"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / f"{folder}.md").touch()
    for name in (".hidden.md", "AGENTS.md", "Dũng.md", "Đăng.md", "Zed.md", "CA\u0301.MD"):
        (tmp_path / name).touch()
    (tmp_path / "Links.md").write_text(
        "[[.git.md]]\n[[.hidden.md]]\n[[.agents.md]]\n[[.obsidian.md]]\n", encoding="utf-8"
    )

    scan_source(source, now=NOW)

    assert list(Page.objects.order_by("position").values_list("path", flat=True)) == [
        "AGENTS.md",
        "CÁ.MD",
        "DOCS/DOCS.md",
        "Dũng.md",
        "Đăng.md",
        "Links.md",
        "SANDBOX/SANDBOX.md",
        "TEMPLATES/TEMPLATES.md",
        "Zed.md",
    ]
    assert list(PageLink.objects.order_by("order").values_list("status", flat=True)) == [
        LinkStatus.MISSING_PAGE,
        LinkStatus.OTHER_FILE,
        LinkStatus.OTHER_FILE,
        LinkStatus.OTHER_FILE,
    ]
    assert Page.objects.get(path="CÁ.MD").problems == []


def test_scan_records_unreadable_content_and_handles_utf8_bom_and_crlf(
    source: Source, tmp_path: Path
) -> None:
    (tmp_path / "Bad.md").write_bytes(b"\xff")
    large = tmp_path / "Large.md"
    with large.open("wb") as file:
        file.truncate(2 * 1024 * 1024 + 1)
    (tmp_path / "Good.md").write_bytes(b"\xef\xbb\xbf---\r\nstate: draft\r\n---\r\n# Good\r\n")

    result = scan_source(source, now=NOW)

    assert result.problem_pages == 2
    assert Page.objects.get(path="Bad.md").problems == ["Không phải UTF-8"]
    assert Page.objects.get(path="Bad.md").html == ""
    oversized = Page.objects.get(path="Large.md")
    assert oversized.problems == ["File lớn hơn 2 MB, app không đọc."]
    assert oversized.sha256 == ""
    assert oversized.html == ""
    assert oversized.frontmatter == {}
    assert Page.objects.get(path="Good.md").frontmatter == {"state": "draft"}
    heading = PageHeading.objects.get()
    assert (heading.text, heading.line) == ("Good", 4)


def test_missing_or_unset_root_leaves_the_index_intact(source: Source, tmp_path: Path) -> None:
    (tmp_path / "Keep.md").touch()
    scan_source(source, now=NOW)
    old = Page.objects.get()
    missing = tmp_path / "not-a-folder"
    missing.touch()

    for root in (missing, tmp_path / "gone"):
        with pytest.raises(SourceFolderMissing) as error:
            scan_source(Source(source.key, source.label, root), now=NOW)
        assert error.value.message == (
            f"Không thấy thư mục Ideaverse: {root}. Sửa IDEAVERSE_PATH trong "
            "file .env rồi khởi động lại app."
        )
    with pytest.raises(SourceNotConfigured) as not_configured:
        scan_source(Source(source.key, source.label, None), now=NOW)
    assert not_configured.value.message == (
        "Chưa đặt thư mục Ideaverse. Thêm IDEAVERSE_PATH vào file .env rồi khởi động lại app."
    )
    assert Page.objects.get().pk == old.pk


def test_file_count_limit_fails_before_any_read_or_write(source: Source, tmp_path: Path) -> None:
    (tmp_path / "Keep.md").touch()
    scan_source(source, now=NOW)
    old = Page.objects.get()

    class OverLimitFolder:
        def walk(self) -> Iterator[FileInfo]:
            return (FileInfo(f"{i}.md", 1, NOW) for i in range(20_001))

        def read(self, path: str) -> bytes:
            pytest.fail("An over-limit source must not read any file")

    with pytest.raises(TooManyFiles) as error:
        scan_source(source, now=NOW, folder=OverLimitFolder())
    assert error.value.message == (
        f"Thư mục {tmp_path} có hơn 20 000 file, chắc không phải vault Ideaverse. "
        "Kiểm tra IDEAVERSE_PATH trong file .env."
    )
    assert Page.objects.get().pk == old.pk


def test_read_error_keeps_previous_rows_and_resolves_their_original_link_kind(
    source: Source, tmp_path: Path
) -> None:
    sub = tmp_path / "Sub"
    sub.mkdir()
    (sub / "Keep.md").write_text("# Title\n[Destination](Destination.md)\n", encoding="utf-8")
    (tmp_path / "Destination.md").touch()
    scan_source(source, now=NOW)
    original = PageLink.objects.get()
    assert original.target_page == Page.objects.get(path="Destination.md")
    original_html = Page.objects.get(path="Sub/Keep.md").html
    assert original_html is not None
    assert f'href="{original.target_page_id}"' in original_html
    (sub / "Destination.md").touch()
    (tmp_path / "New.md").touch()

    class LockedFiles(LocalFolder):
        def read(self, path: str) -> bytes:
            if path in ("Sub/Keep.md", "New.md"):
                raise PermissionError
            return super().read(path)

    result = scan_source(source, now=NOW, folder=LockedFiles(tmp_path))

    assert result.problem_pages == 2
    assert result.changed == 0
    assert PageHeading.objects.get().text == "Title"
    link = PageLink.objects.get()
    assert link.pk == original.pk
    assert link.target_page == Page.objects.get(path="Sub/Destination.md")
    assert Page.objects.get(path="Sub/Keep.md").problems == ["Không đọc được file lúc quét."]
    assert Page.objects.get(path="Sub/Keep.md").html == original_html
    assert Page.objects.get(path="New.md").html is None
    assert Page.objects.get(path="New.md").sha256 == ""
    assert scan_source(source, now=NOW).problem_pages == 0


def test_scan_does_not_follow_file_or_directory_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "Vault"
    root.mkdir()
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "CANARY-PRIVATE.md").write_text("# CANARY-PRIVATE", encoding="utf-8")
    try:
        (root / "Link.md").symlink_to(outside / "CANARY-PRIVATE.md")
        (root / "LinkDir").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("This account cannot create symlinks")

    source = Source("ideaverse", "Ideaverse", root)
    assert scan_source(source, now=NOW).total == 0
    assert not Page.objects.exists()


@pytest.mark.parametrize("use_junction_root", [False, True])
def test_scan_skips_a_nested_junction_even_if_the_source_root_is_a_junction(
    tmp_path: Path, use_junction_root: bool
) -> None:
    winapi = pytest.importorskip("_winapi")
    root = tmp_path / "Vault"
    root.mkdir()
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "CANARY-PRIVATE.md").touch()
    try:
        winapi.CreateJunction(str(outside), str(root / "Junction"))
        if use_junction_root:
            junction_root = tmp_path / "Configured"
            winapi.CreateJunction(str(root), str(junction_root))
            root = junction_root
    except OSError:
        pytest.skip("This account cannot create junctions")
    (root / "Local.md").write_text("# Local\n", encoding="utf-8")

    source = Source("ideaverse", "Ideaverse", root)
    assert scan_source(source, now=NOW).total == 1
    assert Page.objects.get().path == "Local.md"
    assert PageHeading.objects.get().text == "Local"


def test_scan_keeps_the_first_of_two_nfc_equivalent_paths(source: Source, tmp_path: Path) -> None:
    (tmp_path / "CA\u0301.md").write_text("# First\n", encoding="utf-8")
    try:
        with (tmp_path / "CÁ.md").open("x", encoding="utf-8") as duplicate:
            duplicate.write("# Second\n")
    except FileExistsError:
        pytest.skip("This filesystem treats NFC-equivalent names as the same file")

    assert scan_source(source, now=NOW).total == 1
    assert Page.objects.get().path == "CÁ.md"
    assert PageHeading.objects.get().text == "First"


def test_index_models_display_their_ids(source: Source, tmp_path: Path) -> None:
    (tmp_path / "Sample.md").write_text("# Title\n[[#Title]]\n", encoding="utf-8")
    scan_source(source, now=NOW)

    for row in (Page.objects.get(), PageHeading.objects.get(), PageLink.objects.get()):
        assert str(row) == str(row.pk)


def test_rescan_repairs_stale_parser_rows_without_counting_a_file_edit(
    source: Source, tmp_path: Path
) -> None:
    (tmp_path / "Sample.md").write_text(
        "Line one\nLine two\n===\n\nGiá $5 và [[Missing]] $10\n", encoding="utf-8"
    )
    scan_source(source, now=NOW)
    page = Page.objects.get()
    # Simulate the previous parser's output for precisely the same bytes.
    PageHeading.objects.filter(page=page).update(text="Line oneLine two")
    PageLink.objects.filter(page=page).delete()

    result = scan_source(source, now=NOW)

    assert (result.changed, result.broken) == (0, 1)
    assert PageHeading.objects.get(page=page).text == "Line one Line two"
    link = PageLink.objects.get(page=page)
    assert link.target == "Missing"
    scan_source(source, now=NOW)
    assert PageLink.objects.get(page=page).pk == link.pk


def test_rescan_shows_new_markup_in_a_page_whose_bytes_did_not_change(
    source: Source, tmp_path: Path
) -> None:
    (tmp_path / "Sample.md").write_text(
        "==Sáng==[^1]\n\n- [x] xong\n\n[^1]: Theo [[Sample]]\n", encoding="utf-8"
    )
    scan_source(source, now=NOW)
    page = Page.objects.get()
    html = page.html
    # Simulate what the app stored before it knew this markup, for the same bytes.
    Page.objects.update(html="<p>==Sáng==[^1]</p>")
    PageLink.objects.all().delete()

    result = scan_source(source, now=NOW)

    assert result.changed == 0
    page.refresh_from_db()
    assert page.html == html
    assert page.html is not None
    assert "<mark>Sáng</mark>" in page.html
    assert "☑ xong" in page.html
    assert f'Theo <a href="{page.pk}" class="internal-link"' in page.html
    link = PageLink.objects.get()
    assert (link.target, link.line, link.status) == ("Sample", 5, LinkStatus.OK)
