import re
from pathlib import Path

import pytest
from django.contrib import messages
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import Settings

from apps.reader.adapters import MAX_PAGE_BYTES
from apps.reader.models import Page, PageLink
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

PAGES = "/admin/reader/page/"
LINKS = "/admin/reader/pagelink/"
SCAN = f"{PAGES}scan/"
READ = f"{PAGES}read/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(settings: Settings, tmp_path: Path) -> Client:
    settings.IDEAVERSE_DIR = tmp_path
    client = make_owner_client()
    unlock(client)
    return client


def test_public_admin_requires_pin_without_exposing_index(owner: Client, tmp_path: Path) -> None:
    (tmp_path / "CANARY-PRIVATE.md").write_text(
        "# CANARY-PRIVATE\n[[CANARY-PRIVATE]]", encoding="utf-8"
    )
    owner.post(SCAN)
    page = Page.objects.get()
    link = PageLink.objects.get()
    assert "CANARY-PRIVATE" in owner.get(f"{PAGES}{page.pk}/change/").content.decode()
    owner.post("/privacy/lock/")
    for url in (PAGES, LINKS, f"{PAGES}{page.pk}/change/", f"{LINKS}{link.pk}/change/"):
        response = owner.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith("/privacy/unlock/")
        assert "CANARY-PRIVATE" not in str(response.headers) + response.content.decode()
    (tmp_path / "Another.md").touch()
    response = owner.post(SCAN)
    assert response["Location"].startswith("/privacy/unlock/")
    assert Page.objects.count() == 1


def test_page_list_shows_the_scan_button_help_and_empty_text(owner: Client) -> None:
    response = owner.get(PAGES)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Vault Obsidian" in html
    assert "Chưa quét vault. Bấm “Quét lại Ideaverse”." in html
    assert "Trang là file .md trong vault, đọc từ thư mục trên máy này." in html
    assert f'<form method="post" action="{SCAN}">' in html
    assert "csrfmiddlewaretoken" in html
    assert "changelist-search" not in html
    assert response.context["cl"].list_per_page == 500
    assert owner.get(SCAN).status_code == 405


def test_reader_requires_pin_and_start_shows_empty_hint(owner: Client) -> None:
    response = owner.get(READ)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Chọn một trang ở cây bên trái để đọc." in html
    assert "Chưa quét vault. Bấm “Quét lại Ideaverse”." in html
    assert "Danh sách trang" in html
    assert f'href="{reverse("admin:assistant_chunk_ask")}">Hỏi trợ lý' in html
    assert f'href="{reverse("admin:assistant_chunk_search")}">Chỉ mục tìm kiếm' in html
    assert "Mục lục" not in html
    assert 'id="nav-sidebar"' not in html

    owner.post("/privacy/lock/")
    for url in (READ, f"{READ}{new_id()}"):
        response = owner.get(url)
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/privacy/unlock/")


def test_scan_returns_to_assistant_pages(owner: Client) -> None:
    job, page = new_id(), new_id()
    destinations = [
        ({"destination": "search"}, reverse("admin:assistant_chunk_search")),
        (
            {"destination": "ask", "page": str(page)},
            f"{reverse('admin:assistant_chunk_ask')}?page={page}",
        ),
        (
            {"destination": "answer", "job": str(job)},
            reverse("admin:assistant_chunk_answer", args=[job]),
        ),
    ]
    for data, location in destinations:
        response = owner.post(SCAN, data)
        assert response.status_code == 302
        assert response.headers["Location"] == location


def test_reader_walkthrough_tree_links_headings_and_backlinks(
    owner: Client, tmp_path: Path
) -> None:
    folder = tmp_path / "CORE" / "Nhân Vật"
    folder.mkdir(parents=True)
    (tmp_path / "DOCS").mkdir()
    (tmp_path / "DOCS" / "Hướng dẫn.md").touch()
    (folder / "Lam Phong.md").write_text(
        "---\naliases: [Tiểu Phong, Tiểu Lam]\n---\n"
        "> [!abstract] Tóm tắt\n> Văn bản\n\n> [!note]- Chi tiết\n> Nội dung\n\n"
        "## Thân thế\n## Năng lực\n### Linh văn\n"
        "[[Thành Bạch Vân#Lịch sử]] [[Hắc Long]] ![[Bảng Nhân Vật.base]]\n\n"
        "| A |\n| - |\n| B |\n\n$$E = mc^2$$",
        encoding="utf-8",
    )
    (folder / "Bảng Nhân Vật.base").touch()
    (folder / "Hệ Thống Linh Văn.md").write_text("[[Lam Phong]] [[Lam Phong]]", encoding="utf-8")
    (folder / "Thành Bạch Vân.md").write_text("# Lịch sử\n[[Lam Phong]]", encoding="utf-8")
    owner.post(SCAN)
    page = Page.objects.get(title="Lam Phong")
    city = Page.objects.get(title="Thành Bạch Vân")
    start = owner.get(READ).content.decode()
    assert "Chọn một trang ở cây bên trái để đọc." in start
    assert re.search(r"<details>\s*<summary>CORE</summary>", start)
    assert "Chưa quét vault." not in start

    response = owner.get(f"{READ}{page.pk}")
    html = response.content.decode()
    assert response.status_code == 200
    assert "<title>Đọc vault</title>" in html
    assert f'href="{reverse("admin:assistant_chunk_ask")}">Hỏi trợ lý' in html
    assert f'href="{reverse("admin:assistant_chunk_search")}">Chỉ mục tìm kiếm' in html
    assert 'id="nav-sidebar"' not in html
    assert "Ideaverse / CORE / Nhân Vật" in html
    assert re.search(r"Sửa lần cuối \d\d/\d\d/\d{4} \d\d:\d\d", html)
    assert "Thuộc tính" in html
    assert "aliases: Tiểu Phong, Tiểu Lam" in html
    assert re.search(r"<details open>\s*<summary>CORE</summary>", html)
    assert re.search(r"<details open>\s*<summary>Nhân Vật</summary>", html)
    assert re.search(r"<details>\s*<summary>DOCS</summary>", html)
    assert 'aria-current="page">Lam Phong' in html
    assert 'data-callout="abstract"' in html
    assert "Tóm tắt</div>" in html
    assert '<details class="callout" data-callout="note">' in html
    assert "<table>" in html
    assert "E = mc^2" in html
    assert "Mục lục" in html
    assert 'href="#h-3">Linh văn</a>' in html
    assert "Liên kết tới trang này" in html
    assert "(2 lần)" in html
    assert f'href="{city.pk}#h-1"' in html
    assert "Thành Bạch Vân &gt; Lịch sử" in html
    assert 'title="Không có trang này">Hắc Long</span>' in html
    assert "Tệp Bảng Nhân Vật.base: mở trong Obsidian để xem." in html
    assert '<h1 id="h-1">Lịch sử</h1>' in owner.get(f"{READ}{city.pk}").content.decode()


def test_reader_scan_reopens_page_and_renamed_page_404_keeps_tree(
    owner: Client, tmp_path: Path
) -> None:
    path = tmp_path / "Old.md"
    path.write_text("First", encoding="utf-8")
    assert owner.post(SCAN, {"page": "start"}).headers["Location"] == READ
    page = Page.objects.get()
    url = f"{READ}{page.pk}"
    path.write_text("Second", encoding="utf-8")

    response = owner.post(SCAN, {"page": str(page.pk)}, follow=True)
    assert response.redirect_chain == [(url, 302)]
    html = response.content.decode()
    assert "1 đổi" in html
    assert "<p>Second</p>" in html
    assert owner.post(SCAN, {"page": "bad"}).headers["Location"] == READ

    path.rename(tmp_path / "New.md")
    owner.post(SCAN)
    response = owner.get(url)
    assert response.status_code == 404
    html = response.content.decode()
    assert "Không có trang này nữa (có thể đã đổi tên hoặc xoá trong Obsidian)." in html
    assert f'href="{READ}{Page.objects.get().pk}">New</a>' in html


def test_reader_displays_empty_not_read_and_not_rendered_pages(
    owner: Client, tmp_path: Path
) -> None:
    (tmp_path / "Empty.md").touch()
    with (tmp_path / "Large.md").open("wb") as stream:
        stream.truncate(MAX_PAGE_BYTES + 1)
    owner.post(SCAN)
    empty = Page.objects.get(title="Empty")
    html = owner.get(f"{READ}{empty.pk}").content.decode()
    assert "Trang trống." in html
    assert "Chưa có trang nào liên kết tới trang này." in html
    assert "Mục lục" not in html
    large = Page.objects.get(title="Large")
    assert "Không hiển thị được trang này: File lớn hơn 2 MB, app không đọc." in (
        owner.get(f"{READ}{large.pk}").content.decode()
    )

    Page.objects.filter(pk=empty.pk).update(html=None)
    assert "Trang này chưa được hiển thị. Bấm “Quét lại Ideaverse”." in (
        owner.get(f"{READ}{empty.pk}").content.decode()
    )


def test_reader_distinguishes_an_empty_page_with_frontmatter_errors(
    owner: Client, tmp_path: Path
) -> None:
    (tmp_path / "Empty.md").write_text("---\n- list\n---\n", encoding="utf-8")
    owner.post(SCAN)

    html = owner.get(f"{READ}{Page.objects.get().pk}").content.decode()

    assert "Vấn đề: Frontmatter không phải dạng" in html
    assert "Trang trống." in html


def test_reader_links_from_index_and_escapes_metadata(owner: Client, tmp_path: Path) -> None:
    (tmp_path / "Sample.md").write_text(
        "---\ntest: '<b>Example</b>'\n---\n**Body**", encoding="utf-8"
    )
    owner.post(SCAN)
    page = Page.objects.get()
    Page.objects.filter(pk=page.pk).update(title="<b>Title</b>")
    url = f"{READ}{page.pk}"
    listing = owner.get(PAGES).content.decode()
    assert f'href="{READ}">Đọc Ideaverse</a>' in listing
    assert f'href="{url}">Đọc</a>' in listing
    assert f'href="{url}">Đọc trang này</a>' in (
        owner.get(f"{PAGES}{page.pk}/change/").content.decode()
    )
    page_html = owner.get(url).content.decode()
    assert "&lt;b&gt;Title&lt;/b&gt;" in page_html
    assert "test: &lt;b&gt;Example&lt;/b&gt;" in page_html
    assert "<strong>Body</strong>" in page_html


def test_scan_post_indexes_vault_and_list_filters_by_problem(owner: Client, tmp_path: Path) -> None:
    (tmp_path / "Đá.md").write_text("# Đích\n[[Dune]]\n[[#Đích]]\n", encoding="utf-8")
    (tmp_path / "Dune.md").write_bytes(b"\xff")

    response = owner.post(SCAN, follow=True)
    html = response.content.decode()
    assert response.status_code == 200
    notice = "Ideaverse: 2 trang (2 mới, 0 đổi, 0 bỏ đi). 0 liên kết hỏng, 1 trang có vấn đề."
    feedback = [(m.level, str(m)) for m in messages.get_messages(response.wsgi_request)]
    assert feedback[-1:] == [(messages.SUCCESS, notice)]
    assert notice in html
    headers = html.split("<thead>", 1)[1].split("</thead>", 1)[0]
    for label in (
        "Trang",
        "Thư mục",
        "Heading",
        "Liên kết ra",
        "Liên kết tới",
        "Vấn đề",
        "Sửa lần cuối",
    ):
        assert label in headers
    rows = list(response.context["cl"].result_list)
    assert [row.title for row in rows] == ["Dune", "Đá"]
    assert [(row.heading_count, row.outgoing_count, row.incoming_count) for row in rows] == [
        (0, 0, 1),
        (1, 2, 0),
    ]
    assert "Không phải UTF-8" in html
    assert [r.title for r in owner.get(PAGES, {"van-de": "yes"}).context["cl"].result_list] == [
        "Dune"
    ]
    assert [r.title for r in owner.get(PAGES, {"van-de": "no"}).context["cl"].result_list] == ["Đá"]


def test_scan_error_is_displayed_and_keeps_existing_index(
    owner: Client, tmp_path: Path, settings: Settings
) -> None:
    (tmp_path / "Keep.md").touch()
    owner.post(SCAN)

    missing = tmp_path / "missing"
    settings.IDEAVERSE_DIR = missing
    response = owner.post(SCAN, follow=True)

    notice = (
        f"Không thấy thư mục Ideaverse: {missing}. Sửa IDEAVERSE_PATH trong "
        "file .env rồi khởi động lại app."
    )
    feedback = [(m.level, str(m)) for m in messages.get_messages(response.wsgi_request)]
    assert feedback[-1:] == [(messages.ERROR, notice)]
    assert notice in response.content.decode()
    assert Page.objects.get().title == "Keep"


def test_page_detail_shows_tables_escaped_text_and_only_read_actions(
    owner: Client, tmp_path: Path
) -> None:
    (tmp_path / "From.md").write_text("[[Focus#Focus]]", encoding="utf-8")
    (tmp_path / "Focus.md").write_text(
        '---\naliases: [Two, Names]\nunsafe: "<script>test</script>"\n---\n'
        "# Focus\n[[#Focus]]\n![[Missing]]\n",
        encoding="utf-8",
    )
    owner.post(SCAN)
    page = Page.objects.get(path="Focus.md")
    origin = Page.objects.get(path="From.md")
    url = f"{PAGES}{page.pk}/change/"

    response = owner.get(url)
    html = response.content.decode()
    assert response.status_code == 200
    for label in (
        "Đường dẫn",
        "Nguồn",
        "Sửa lần cuối",
        "Cỡ",
        "Frontmatter",
        "Vấn đề",
        "Heading",
        "Liên kết ra",
        "Liên kết tới",
        "Cấp",
        "Dòng",
        "Trạng thái",
        "aliases: Two, Names",
        "&lt;script&gt;test&lt;/script&gt;",
        "#Focus",
        "Missing (nhúng)",
    ):
        assert label in html
    incoming = html.split("<caption>Liên kết tới</caption>", 1)[1].split("</table>", 1)[0]
    assert f'href="{PAGES}{origin.pk}/change/"' in incoming
    assert f'href="{url}"' not in incoming
    assert "Focus" not in html.split("<title>", 1)[1].split("</title>", 1)[0]
    assert "<script>test</script>" not in html
    assert owner.post(url, {"path": "Other.md"}).status_code == 403
    link = PageLink.objects.order_by("order").first()
    assert link is not None
    for route, pk in ((PAGES, page.pk), (LINKS, link.pk)):
        assert owner.get(f"{route}add/").status_code == 403
        assert owner.post(f"{route}{pk}/delete/").status_code == 403
    assert page.path == Page.objects.get(pk=page.pk).path


def test_link_list_defaults_to_broken_and_offers_each_status(owner: Client, tmp_path: Path) -> None:
    for folder in ("A", "B"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "Twin.md").touch()
    (tmp_path / "Draw.canvas").touch()
    (tmp_path / "Link source.md").write_text(
        "# Here\n![[Lost]] [[Twin]]\n[[Draw.canvas]] [[#Here]] [[#Absent]]", encoding="utf-8"
    )
    owner.post(SCAN)

    response = owner.get(LINKS)
    assert response.status_code == 200
    assert [r.target for r in response.context["cl"].result_list] == ["Lost", ""]
    html = response.content.decode()
    for label in (
        "Từ trang",
        "Dòng",
        "Liên kết",
        "Tới trang",
        "Trạng thái",
        "Hỏng",
        "Nhiều trang cùng tên",
        "Tệp không phải trang",
        "Đúng",
        "Tất cả",
        "Lost (nhúng)",
        "#Absent",
    ):
        assert label in html
    for filter_key, orders in {
        "ambiguous": [2],
        "other_file": [3],
        "ok": [4],
        "all": [1, 2, 3, 4, 5],
    }.items():
        filtered = owner.get(LINKS, {"trang-thai": filter_key})
        assert [row.order for row in filtered.context["cl"].result_list] == orders
