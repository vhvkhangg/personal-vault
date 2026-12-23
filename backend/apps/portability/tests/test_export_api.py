"""Export over HTTP and on the admin home page (docs/modules/portability.md → API)."""

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.portability.selectors import CrossSiteExportRefused
from apps.vault.selectors import NotFoundError
from tests.helpers import make_owner_client, unlock


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


@pytest.mark.django_db
def test_the_modules_that_can_be_exported(client_public: Client) -> None:
    listed = client_public.get("/api/export").json()
    assert {"module": "fiction", "title": "Truyện"} in listed
    assert {"module": "film", "title": "Phim"} in listed


@pytest.mark.django_db
def test_a_download_is_a_markdown_attachment(client_public: Client) -> None:
    make_fiction("Truyện thử")
    response = client_public.get("/api/export/fiction")
    assert response.status_code == 200
    assert response["Content-Type"] == "text/markdown; charset=utf-8"
    assert response["Content-Disposition"] == 'attachment; filename="fiction.md"'
    assert "no-store" in response["Cache-Control"]
    assert "| Truyện thử |" in response.content.decode()


@pytest.mark.django_db
def test_an_unknown_module_answers_like_the_rest_of_the_api(client_public: Client) -> None:
    response = client_public.get("/api/export/nothing")
    assert (response.status_code, response.json()) == (
        404,
        {"detail": NotFoundError.public_message},
    )


@pytest.mark.django_db
def test_a_download_with_the_pin_holds_no_nsfw_entry() -> None:
    client = make_owner_client()
    unlock(client)
    make_fiction("Truyện thường")
    make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    response = client.get("/api/export/fiction")
    assert response["Content-Disposition"] == 'attachment; filename="fiction.md"'
    assert "Truyện thường" in response.content.decode()
    assert "CANARY-PRIVATE" not in response.content.decode()


SECTION_TITLES = {
    "fiction": "Truyện (NSFW)",
    "film": "Phim (NSFW)",
    "people": "Người (NSFW)",
    "accounts": "Tài khoản (NSFW)",
    "collections": "Bộ sưu tập (NSFW)",
}


@pytest.mark.django_db
def test_the_section_lists_and_gives_only_the_modules_that_can_be_nsfw(
    client_public: Client,
) -> None:
    unlock(client_public)
    listed = client_public.get("/api/nsfw/export").json()
    assert {row["module"]: row["title"] for row in listed} == SECTION_TITLES
    make_fiction("Truyện thường")
    make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    response = client_public.get("/api/nsfw/export/fiction")
    assert response["Content-Disposition"] == 'attachment; filename="fiction-nsfw.md"'
    assert "no-store" in response["Cache-Control"]
    text = response.content.decode()
    assert text.startswith("# Truyện (NSFW)\n")
    assert "Riêng CANARY-PRIVATE" in text
    assert "Truyện thường" not in text
    missing = client_public.get("/api/nsfw/export/nothing")
    for module in ("notes", "wallets", "ledger", "places", "feed-sources", "articles"):
        refused = client_public.get(f"/api/nsfw/export/{module}")
        assert (refused.status_code, refused.content) == (404, missing.content), module


@pytest.mark.django_db
def test_the_section_gives_no_file_without_the_pin(client_public: Client) -> None:
    make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    for path in ("/api/nsfw/export", "/api/nsfw/export/fiction"):
        assert client_public.get(path).status_code == 403


@pytest.mark.django_db
def test_the_admin_home_page_has_one_link_per_export(client_public: Client) -> None:
    page = client_public.get("/admin/").content.decode()
    assert "Xuất / nhập dữ liệu" in page
    assert "/api/nsfw/" not in page
    assert "(NSFW)" not in page
    unlock(client_public)
    with_pin = client_public.get("/admin/").content.decode()
    for shown in (page, with_pin):
        for module in ("fiction", "film", "notes"):
            link = f'<a href="/api/export/{module}">Tải về (không có mục NSFW)</a>'
            assert link in shown
            assert shown.count(f"/api/export/{module}") == 1
    assert with_pin.count("/api/nsfw/export/") == len(SECTION_TITLES)
    for module, title in SECTION_TITLES.items():
        assert f'<a href="/api/nsfw/export/{module}">{title}</a>' in with_pin


@pytest.mark.parametrize("path", ["/api/export/fiction", "/api/nsfw/export/fiction"])
@pytest.mark.django_db
def test_another_site_cannot_start_a_download(path: str) -> None:
    client = make_owner_client()
    unlock(client)
    for site in ("cross-site", "same-site"):
        refused = client.get(path, headers={"Sec-Fetch-Site": site})
        assert refused.status_code == 400
        assert refused.json() == {"detail": CrossSiteExportRefused.public_message}
    for site in ("same-origin", "none"):
        assert client.get(path, headers={"Sec-Fetch-Site": site}).status_code == 200
