from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from pytest_django.fixtures import Settings

from apps.reader.models import Page, PageLink
from tests.helpers import make_owner_client, unlock

PAGES = "/admin/reader/page/"
LINKS = "/admin/reader/pagelink/"
SCAN = f"{PAGES}scan/"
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


def test_scan_post_indexes_vault_and_list_filters_by_problem(owner: Client, tmp_path: Path) -> None:
    (tmp_path / "Đá.md").write_text("# Đích\n[[Dune]]\n", encoding="utf-8")
    (tmp_path / "Dune.md").write_bytes(b"\xff")

    response = owner.post(SCAN, follow=True)
    html = response.content.decode()
    assert response.status_code == 200
    assert "Ideaverse: 2 trang (2 mới, 0 đổi, 0 bỏ đi). 0 liên kết hỏng, 1 trang có vấn đề." in html
    for label in (
        "Trang",
        "Thư mục",
        "Heading",
        "Liên kết ra",
        "Liên kết tới",
        "Vấn đề",
        "Sửa lần cuối",
    ):
        assert label in html
    rows = list(response.context["cl"].result_list)
    assert [row.title for row in rows] == ["Dune", "Đá"]
    assert [(row.heading_count, row.outgoing_count, row.incoming_count) for row in rows] == [
        (0, 0, 1),
        (1, 1, 0),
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

    settings.IDEAVERSE_DIR = tmp_path / "missing"
    response = owner.post(SCAN, follow=True)

    assert "Không thấy thư mục Ideaverse:" in response.content.decode()
    assert Page.objects.get().title == "Keep"


def test_pending_scan_error_is_only_shown_in_the_private_session_that_scanned(
    owner: Client, tmp_path: Path, settings: Settings
) -> None:
    settings.IDEAVERSE_DIR = tmp_path / "CANARY-PRIVATE"
    assert owner.post(SCAN).status_code == 302
    parallel_session = Client()
    parallel_session.force_login(get_user_model().objects.get())
    unlock(parallel_session)
    assert "CANARY-PRIVATE" not in parallel_session.get(PAGES).content.decode()
    owner.post("/privacy/lock/")

    public = owner.get(PAGES, follow=True)

    assert public.status_code == 200
    assert "CANARY-PRIVATE" not in public.content.decode()
    assert "Không thấy thư mục Ideaverse" not in public.content.decode()
    unlock(owner)
    assert "CANARY-PRIVATE" not in owner.get(PAGES).content.decode()
    assert "CANARY-PRIVATE" in owner.post(SCAN, follow=True).content.decode()
    assert "CANARY-PRIVATE" not in owner.get(PAGES).content.decode()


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
    assert f'href="{PAGES}{origin.pk}/change/"' in html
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
