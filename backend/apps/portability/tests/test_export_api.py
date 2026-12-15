"""Export over HTTP and on the admin home page (docs/modules/portability.md → API)."""

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.portability.selectors import CrossSiteExportRefused, IncludePrivateNeedsPrivateMode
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
def test_bad_requests_answer_like_the_rest_of_the_api(client_public: Client) -> None:
    assert client_public.get("/api/export/nothing").json() == {
        "detail": NotFoundError.public_message
    }
    refused = client_public.get("/api/export/fiction?include_private=true")
    assert refused.status_code == 400
    assert refused.json() == {"detail": IncludePrivateNeedsPrivateMode.public_message}


@pytest.mark.django_db
def test_private_mode_can_include_private_entries() -> None:
    client = make_owner_client()
    unlock(client)
    make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    response = client.get("/api/export/fiction?include_private=true")
    assert response["Content-Disposition"] == 'attachment; filename="fiction-all.md"'
    assert "CANARY-PRIVATE" in response.content.decode()


@pytest.mark.django_db
def test_the_admin_home_page_links_every_export() -> None:
    client = make_owner_client()
    unlock(client)
    page = client.get("/admin/").content.decode()
    assert "Xuất / nhập dữ liệu" in page
    for module in ("fiction", "film"):
        assert f'href="/api/export/{module}"' in page
        assert f'href="/api/export/{module}?include_private=true"' in page


@pytest.mark.django_db
def test_another_site_cannot_start_a_private_download() -> None:
    client = make_owner_client()
    unlock(client)
    path = "/api/export/fiction?include_private=true"
    for site in ("cross-site", "same-site"):
        refused = client.get(path, headers={"Sec-Fetch-Site": site})
        assert refused.status_code == 400
        assert refused.json() == {"detail": CrossSiteExportRefused.public_message}
    for site in ("same-origin", "none"):
        assert client.get(path, headers={"Sec-Fetch-Site": site}).status_code == 200
    # The PUBLIC-only file reveals nothing private, so any site may link to it.
    public = client.get("/api/export/fiction", headers={"Sec-Fetch-Site": "cross-site"})
    assert public.status_code == 200
