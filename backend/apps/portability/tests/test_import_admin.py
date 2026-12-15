"""The owner import flow through Django admin, with synthetic uploads."""

import json
import logging
from datetime import timedelta
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.fiction.models import Fiction
from apps.fiction.tests.factories import make_fiction
from apps.vault import services as vault
from apps.vault.models import EntryName
from apps.vault.services import clock
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
FICTION = "/admin/import/fiction/"
FILM = "/admin/import/film/"
SESSION = "portability_import"
GONE = "Hết thời gian chờ (30 phút) hoặc file đã được nhập. Tải file lên lại."


@pytest.fixture
def owner() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def upload(
    owner: Client,
    data: bytes,
    name: str = "thử-CANARY-PRIVATE.json",
    url: str = FICTION,
) -> Any:
    return owner.post(url, {"action": "preview", "file": SimpleUploadedFile(name, data)})


def confirm(owner: Client, preview: Any, rows: list[int], *, url: str = FICTION) -> Any:
    return owner.post(
        url,
        {
            "action": "import",
            "fingerprint": preview.context["preview"].fingerprint,
            "chosen": rows,
        },
    )


def test_upload_preview_adjust_ticks_and_write(
    owner: Client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    existing = make_fiction("Thử CANARY-PRIVATE", nsfw=True)
    form = owner.get(FICTION)
    assert all(
        text in form.content.decode()
        for text in (
            "Nhập Truyện từ file",
            "Các cột",
            "Ví dụ JSON",
            "Mỗi dòng (hoặc mỗi mục JSON)",
        )
    )
    shown = upload(
        owner,
        json.dumps(
            [{"Tên": "Thử CANARY-PRIVATE"}, {"Tên": "Khác", "Riêng tư": False}],
            ensure_ascii=False,
        ).encode(),
    )
    page = shown.content.decode()
    assert "1 dòng mới · 1 đã có · 0 có thể trùng · 0 lỗi." in page
    assert f'href="/admin/fiction/fiction/{existing.pk}/change/"' in page
    assert "no-store" in shown["Cache-Control"]
    assert "CANARY-PRIVATE" not in shown.headers.get("Location", "")
    result = confirm(owner, shown, [1])
    assert "Đã nhập 1 truyện, bỏ qua 1 dòng." in result.content.decode()
    assert 'href="/admin/fiction/fiction/"' in result.content.decode()
    assert Fiction.objects.count() == 2
    assert not EntryName.objects.filter(text="Khác").exists()
    assert SESSION not in owner.session
    assert GONE in confirm(owner, shown, [1]).content.decode()
    assert "CANARY-PRIVATE" not in caplog.text


def test_invalid_file_disables_import_and_new_upload_discards_waiting_file(owner: Client) -> None:
    shown = upload(owner, '[{"Tên":"Sách"}]'.encode())
    assert SESSION in owner.session
    bad = upload(owner, '[{"Tên":"Sách","Năm":"20l5","Định dạng":"Manga"}]'.encode())
    assert "disabled" in bad.content.decode()
    assert (
        "Sửa 2 lỗi trong file rồi tải lên lại. Chưa có dòng nào được ghi." in bad.content.decode()
    )
    assert not Fiction.objects.exists()
    refused = upload(owner, b"data", "private.txt")
    assert "Chỉ nhận file .csv hoặc .json." in refused.content.decode()
    assert SESSION not in owner.session
    assert GONE in confirm(owner, shown, [1]).content.decode()


def test_preview_shows_trashed_match_as_text_without_a_link(owner: Client) -> None:
    story = make_fiction("Truyện thử CANARY-PRIVATE", nsfw=True)
    vault.trash_entry(story.pk, mode=PrivacyMode.PRIVATE, now=clock.now())
    shown = upload(owner, "Tên\nTruyện thử CANARY-PRIVATE".encode(), "book.csv")
    page = shown.content.decode()
    assert "Truyện thử CANARY-PRIVATE (trong thùng rác)" in page
    assert str(story.pk) not in page
    assert owner.get(f"{FICTION}trash/{story.pk}/").status_code == 404


def test_admin_refuses_non_utf8_csv_with_excel_instructions(owner: Client) -> None:
    response = upload(owner, "Tên\nSách".encode("cp1252"), "excel.csv")
    assert (
        "File không phải UTF-8. Trong Excel chọn Lưu thành “CSV UTF-8 (Comma delimited)” "
        "rồi tải lên lại."
    ) in response.content.decode()
    assert SESSION not in owner.session


def test_nothing_chosen_then_cancel(owner: Client) -> None:
    shown = upload(owner, "Tên\nSách".encode(), "book.csv")
    assert "Chưa chọn dòng nào để nhập." in confirm(owner, shown, []).content.decode()
    cancelled = owner.post(FICTION, {"action": "cancel"})
    assert "Đã hủy, chưa ghi gì." in cancelled.content.decode()
    assert SESSION not in owner.session
    assert not Fiction.objects.exists()


def test_expired_file_or_different_module_cannot_be_imported(owner: Client) -> None:
    shown = upload(owner, "Tên\nSách".encode(), "book.csv")
    assert GONE in confirm(owner, shown, [2], url=FILM).content.decode()
    assert SESSION not in owner.session
    shown = upload(owner, "Tên\nSách".encode(), "book.csv")
    session = owner.session
    session[SESSION]["at"] = (clock.now() - timedelta(minutes=31)).isoformat()
    session.save()
    assert GONE in confirm(owner, shown, [2]).content.decode()
    assert SESSION not in owner.session


def test_changed_data_renders_a_fresh_preview_and_requires_another_click(owner: Client) -> None:
    shown = upload(owner, "Tên\nSách\nPhim".encode(), "book.csv")
    make_fiction("Sách")
    changed = confirm(owner, shown, [2, 3])
    assert "Dữ liệu đã đổi từ lúc xem trước. Xem lại rồi bấm Nhập." in changed.content.decode()
    assert not changed.context["preview"].rows[0].ticked
    assert Fiction.objects.count() == 1
    done = confirm(owner, changed, [3])
    assert "Đã nhập 1 truyện, bỏ qua 1 dòng." in done.content.decode()


@pytest.mark.parametrize(
    ("path", "module", "start"),
    [
        (FICTION, "fiction", "Tên,Tên khác,Định dạng,Quốc gia"),
        (FILM, "film", "Tên,Tên khác,Định dạng,Hình thức"),
    ],
)
def test_download_contains_only_bom_and_header(
    owner: Client, path: str, module: str, start: str
) -> None:
    response = owner.get(path + "template.csv")
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert response["Content-Disposition"] == f'attachment; filename="{module}-template.csv"'
    assert response.content.decode("utf-8").startswith("\ufeff" + start)
    assert response.content.decode("utf-8-sig").splitlines()[0].endswith(",Nhận xét")
    assert len(response.content.splitlines()) == 1
    assert "no-store" in response["Cache-Control"]


def test_admin_home_links_both_importers_and_rejects_unknown_module(owner: Client) -> None:
    home = owner.get("/admin/").content.decode()
    assert "Xuất / nhập dữ liệu" in home
    assert f'href="{FICTION}">Nhập từ file' in home
    assert f'href="{FILM}">Nhập từ file' in home
    assert owner.get("/admin/import/unknown/").status_code == 404


@pytest.mark.parametrize("path", [FICTION, FILM, FICTION + "template.csv", FILM + "template.csv"])
def test_public_mode_redirects_to_pin_for_all_import_urls(path: str) -> None:
    client = make_owner_client()
    make_fiction("Thử CANARY-PRIVATE", nsfw=True)
    for method in (client.get, client.post):
        response = method(path, {"action": "preview"})
        assert response.status_code == 302
        assert response["Location"].startswith("/privacy/unlock/?next=")
        assert b"CANARY-PRIVATE" not in response.content


def test_locked_confirmation_cannot_replay_the_waiting_private_preview(owner: Client) -> None:
    shown = upload(
        owner,
        '[{"Tên":"Sách CANARY-PRIVATE","Riêng tư":true}]'.encode(),
    )
    assert b"CANARY-PRIVATE" in shown.content
    assert SESSION in owner.session
    assert owner.post("/api/privacy/lock").status_code == 204

    locked = confirm(owner, shown, [1])
    assert locked.status_code == 302
    assert locked["Location"].startswith("/privacy/unlock/?next=")
    assert "CANARY-PRIVATE" not in locked["Location"]
    assert b"CANARY-PRIVATE" not in locked.content
    assert not Fiction.objects.exists()

    unlock(owner)
    done = confirm(owner, shown, [1])
    assert "Đã nhập 1 truyện." in done.content.decode()
    assert Fiction.objects.count() == 1


def test_admin_refuses_posts_without_csrf(owner: Client) -> None:
    owner.handler.enforce_csrf_checks = True
    assert upload(owner, b"[]").status_code == 403


def test_post_with_every_row_checked_fits_djangos_form_field_limit(owner: Client) -> None:
    # A stale form reaches confirmation without the test needing to write 1,000 works.
    response = owner.post(
        FICTION,
        {
            "action": "import",
            "fingerprint": "older-preview",
            "chosen": list(range(1, 1001)),
            "csrfmiddlewaretoken": "test-client-does-not-enforce-it",
        },
    )
    assert response.status_code == 200
    assert GONE in response.content.decode()
