"""The owner import flow through Django admin, with synthetic uploads."""

import base64
import json
import logging
from collections.abc import Collection
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.fiction.models import Fiction
from apps.fiction.tests.factories import make_fiction
from apps.knowledge.models import Note
from apps.people.models import Credit
from apps.vault import selectors as reads
from apps.vault import services as vault
from apps.vault.models import EntryName, NameLanguage
from apps.vault.services import clock
from shared.privacy import PrivacyMode
from tests.helpers import PIN, make_owner_client, unlock

pytestmark = pytest.mark.django_db
FICTION = "/admin/import/fiction/"
FILM = "/admin/import/film/"
NOTES = "/admin/import/notes/"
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
            "Mỗi dòng (hoặc mỗi mục JSON, mỗi file .md) là một truyện.",
            "File CSV hoặc JSON, hoặc các file .md",
            "Có thể chọn nhiều file .md cùng lúc, tối đa 1.000 file.",
            'accept=".csv,.json,.md" multiple',
            "Ví dụ file .md",
            "# Kiếm Mộng Giang Hồ",
        )
    )
    shown = upload(
        owner,
        json.dumps(
            [{"Tên": "Thử CANARY-PRIVATE"}, {"Tên": "Khác", "NSFW": False}],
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
    assert "Chỉ nhận file .csv, .json hoặc .md." in refused.content.decode()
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
    assert (
        "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện hay người mà file nhắc tới). "
        "Xem lại rồi bấm Nhập." in changed.content.decode()
    )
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


@pytest.mark.parametrize(
    "path",
    [FICTION, FILM, NOTES, FICTION + "template.csv", FILM + "template.csv", NOTES + "template.csv"],
)
def test_import_urls_open_with_the_login_alone(path: str) -> None:
    make_fiction("Thử CANARY-PRIVATE", nsfw=True)
    response = make_owner_client().get(path)
    assert response.status_code == 200
    assert b"CANARY-PRIVATE" not in response.content
    assert Client().get(path)["Location"].startswith("/admin/login/")
    assert Client().post(path)["Location"].startswith("/admin/login/")


NSFW_NOTICE = "File có 1 mục NSFW. Nhập PIN để nhập cả file."
NEEDS_PIN = "Mục NSFW: nhập PIN để nhập."


def test_a_mixed_file_waits_for_the_pin_and_then_goes_in() -> None:
    client = make_owner_client()
    data = '[{"Tên":"Sách thường"},{"Tên":"Sách CANARY-PRIVATE","NSFW":true}]'.encode()
    shown = upload(client, data, "books.json")
    page = shown.content.decode()
    assert "CANARY-PRIVATE" not in page
    assert NSFW_NOTICE in page
    assert f'href="/privacy/unlock/?next={FICTION}">Nhập PIN</a>' in page
    assert f"<li>{NEEDS_PIN}</li>" in page
    assert "lỗi trong file rồi tải lên lại" not in page  # nothing in the file is wrong
    assert "disabled" in page
    refused = confirm(client, shown, [1, 2]).content.decode()
    assert NEEDS_PIN in refused
    assert "CANARY-PRIVATE" not in refused
    assert not Fiction.objects.exists()

    assert "Sách thường" in client.get(FICTION).content.decode()  # the file still waits
    opened = client.post("/privacy/unlock/", {"pin": PIN, "next": FICTION}, follow=True)
    assert opened.redirect_chain == [(FICTION, 302)]
    page = opened.content.decode()
    assert "Sách CANARY-PRIVATE" in page
    assert NSFW_NOTICE not in page
    assert "Đã nhập 2 truyện." in confirm(client, opened, [1, 2]).content.decode()
    assert Fiction.objects.get(nsfw=True).names.get().text == "Sách CANARY-PRIVATE"
    assert "Sách thường" not in client.get(FICTION).content.decode()


def test_taking_the_nsfw_rows_out_of_the_file_works_without_the_pin() -> None:
    client = make_owner_client()
    upload(client, '[{"Tên":"Sách"},{"Tên":"Ẩn CANARY-PRIVATE","NSFW":"✓"}]'.encode(), "a.json")
    shown = upload(client, '[{"Tên":"Sách"}]'.encode(), "a.json")
    assert "Đã nhập 1 truyện." in confirm(client, shown, [1]).content.decode()


def test_a_waiting_file_shows_again_only_on_its_own_page_and_until_it_expires() -> None:
    client = make_owner_client()
    upload(client, "Tên\nSách chờ".encode(), "book.csv")
    assert "Sách chờ" in client.get(FICTION).content.decode()
    assert "Sách chờ" not in client.get(FILM).content.decode()
    session = client.session
    session[SESSION]["at"] = (clock.now() - timedelta(minutes=31)).isoformat()
    session.save()
    assert "Sách chờ" not in client.get(FICTION).content.decode()


def test_the_fixed_dedup_texts_carry_no_link_or_name() -> None:
    client = make_owner_client()
    hidden = make_fiction("Kiếm Mộng Giang Hồ CANARY-PRIVATE", nsfw=True)
    shown = upload(client, "Tên\nKiếm Mộng Giang Hồ".encode(), "book.csv")
    page = shown.content.decode()
    assert "Có thể trùng với một mục NSFW" in page
    assert "CANARY-PRIVATE" not in page
    assert str(hidden.pk) not in page
    exact = upload(client, "Tên\nKiếm Mộng Giang Hồ CANARY-PRIVATE".encode(), "book.csv")
    assert "Đã có trong mục NSFW" in exact.content.decode()
    assert str(hidden.pk) not in exact.content.decode()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("private.json", '[{"Tên":"Sách CANARY-PRIVATE","NSFW":true}]'),
        ("CANARY-PRIVATE.md", "---\nNSFW: true\n---\n# Sách CANARY-PRIVATE"),
    ],
)
def test_locked_confirmation_cannot_replay_the_waiting_private_preview(
    owner: Client, name: str, data: str
) -> None:
    shown = upload(owner, data.encode(), name)
    assert b"CANARY-PRIVATE" in shown.content
    assert SESSION in owner.session
    assert owner.post("/api/privacy/lock").status_code == 204

    locked = confirm(owner, shown, [1])
    assert locked.status_code == 200
    page = locked.content.decode()
    assert NEEDS_PIN in page
    assert NSFW_NOTICE in page
    assert "Dữ liệu đã đổi" not in page  # nothing changed but the PIN, and "Nhập" is off
    assert "CANARY-PRIVATE" not in page
    assert not Fiction.objects.exists()
    assert SESSION in owner.session

    unlock(owner)
    done = confirm(owner, shown, [1])
    assert "Đã nhập 1 truyện." in done.content.decode()
    story = Fiction.objects.get()
    assert owner.get(f"/api/nsfw/fiction/{story.pk}").status_code == 200
    assert owner.get(f"/api/fiction/{story.pk}").status_code == 404
    assert owner.post("/api/privacy/lock").status_code == 204
    assert owner.get(f"/api/nsfw/fiction/{story.pk}").status_code == 403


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


def upload_batch(owner: Client, files: list[tuple[str, bytes]], *, url: str = FICTION) -> Any:
    return owner.post(
        url,
        {"action": "preview", "file": [SimpleUploadedFile(name, data) for name, data in files]},
    )


def test_story_markdown_walkthrough(owner: Client, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    data = (
        "---\nTác giả: Lâm Vân\nTrạng thái: Đã đọc\nĐiểm: 9\n"
        'tags: [Cổ Trang, "Kết thúc: HE"]\naliases: [剑梦江湖]\n'
        "bìa: https://example.com/kmgh.jpg\nngày đọc: 2026-03-01\n---\n"
        "# Kiếm Mộng Giang Hồ\n\n## Nhận xét\nMở đầu chậm, từ chương 40 rất cuốn.\n\n"
        "## Trích dẫn\n> Kiếm ở trong lòng."
    ).encode()
    shown = upload(owner, data, "CANARY-PRIVATE.MD")
    assert shown.context["preview"].first_column == "File"
    assert "1 dòng mới · 0 đã có · 0 có thể trùng · 0 lỗi." in shown.content.decode()
    assert "CANARY-PRIVATE.MD" in shown.content.decode()
    done = confirm(owner, shown, [1])
    assert "Đã nhập 1 truyện." in done.content.decode()
    story = Fiction.objects.get()
    assert story.review == (
        "Mở đầu chậm, từ chương 40 rất cuốn.\n\n## Trích dẫn\n> Kiếm ở trong lòng.\n\n"
        "Thông tin khác từ file:\nbìa: https://example.com/kmgh.jpg\nngày đọc: 2026-03-01"
    )
    assert set(EntryName.objects.filter(entry_id=story.pk).values_list("text", flat=True)) == {
        "Kiếm Mộng Giang Hồ",
        "剑梦江湖",
    }
    assert (story.status, story.rating) == ("done", 9)
    assert {tag.name for tag in reads.list_entry_tags(story.pk, mode=PrivacyMode.PRIVATE)} == {
        "Cổ Trang",
        "HE",
    }
    assert "Lâm Vân" in EntryName.objects.values_list("text", flat=True)
    assert "CANARY-PRIVATE" not in caplog.text
    assert "Lâm Vân" not in caplog.text


def test_bad_frontmatter_blocks_confirm_but_checks_other_files(owner: Client) -> None:
    bad = (
        "Thanh Vân Kiếm.md",
        "---\nTác giả: A\nTrạng thái Đã đọc\nĐiểm: 9.5\n---".encode(),
    )
    good = ("A.md", b"")
    shown = upload_batch(owner, [bad, good])
    page = shown.content.decode()
    assert "Frontmatter: lỗi cú pháp ở dòng 3 của file. Mỗi dòng ghi “Cột: giá trị”." in page
    assert "Sửa 1 lỗi trong file rồi tải lên lại. Chưa có dòng nào được ghi." in page
    assert "disabled" in page
    assert [row.name for row in shown.context["preview"].rows if row.ticked] == ["A"]
    confirm(owner, shown, [1])
    assert not Fiction.objects.exists()
    fixed = (bad[0], bad[1].replace("Trạng thái ".encode(), "Trạng thái: ".encode()))
    preview = upload_batch(owner, [fixed, good])
    assert "Điểm: cần là số nguyên từ 1 đến 10 (đang là “9.5”)." in preview.content.decode()


def test_note_markdown_walkthrough_and_admin_navigation(owner: Client) -> None:
    group = vault.create_group(mode=PrivacyMode.PRIVATE, name="Chủ đề thử")
    tag = vault.create_tag(group.pk, name="Kỹ Năng", mode=PrivacyMode.PRIVATE)
    assert f'href="{NOTES}">Nhập từ file' in owner.get("/admin/").content.decode()
    template = owner.get(NOTES + "template.csv")
    assert template["Content-Disposition"] == 'attachment; filename="notes-template.csv"'
    assert template.content.decode("utf-8-sig") == "Tên,Tên khác,Tag,Yêu thích,Nội dung\r\n"
    first = ("Cách pha cà phê phin.md", "Tráng phin.\nChờ nước sôi.".encode())
    second = (
        "Đọc sách nhanh.md",
        (
            "---\ntags: [Kỹ Năng]\nnguồn: https://example.com/doc-nhanh\n---\nĐọc mục lục trước."
        ).encode(),
    )
    shown = upload_batch(owner, [second, first], url=NOTES)
    assert [row.label for row in shown.context["preview"].rows] == [first[0], second[0]]
    assert [row.name for row in shown.context["preview"].rows] == [
        "Cách pha cà phê phin",
        "Đọc sách nhanh",
    ]
    done = confirm(owner, shown, [1, 2], url=NOTES)
    assert "Đã nhập 2 ghi chú." in done.content.decode()
    assert set(Note.objects.values_list("body", flat=True)) == {
        "Tráng phin.\nChờ nước sôi.",
        "---\nnguồn: https://example.com/doc-nhanh\n---\n\nĐọc mục lục trước.",
    }
    note = Note.objects.get(body__endswith="Đọc mục lục trước.")
    assert reads.list_entry_tags(note.pk, mode=PrivacyMode.PRIVATE) == [tag]


def test_notes_import_page_shows_the_available_aliases(owner: Client) -> None:
    page = owner.get(NOTES).content.decode()
    assert "Tên (hoặc title, Tiêu đề)" in page
    assert "Tên khác (hoặc aliases)" in page
    assert "Tag (hoặc tags)" in page


def test_an_imported_markdown_note_shows_after_lock(owner: Client) -> None:
    shown = upload(owner, "# Ghi chú thử\n\nToàn bộ nội dung.".encode(), "note.md", NOTES)
    done = confirm(owner, shown, [1], url=NOTES)
    assert "Đã nhập 1 ghi chú." in done.content.decode()
    assert owner.post("/api/privacy/lock").status_code == 204
    body = owner.get(f"/api/notes/{Note.objects.get().pk}").json()
    assert (body["name"], body["body"]) == ("Ghi chú thử", "Toàn bộ nội dung.")


def test_markdown_duplicate_uses_the_earlier_filename(owner: Client) -> None:
    shown = upload_batch(owner, [("b.md", b"# Same"), ("a.md", b"# Same")])
    assert "Tên: trùng với file “a.md”." in shown.content.decode()


@pytest.mark.parametrize("titles", [b"[One, Two]", b"[]", b"[null]"])
def test_markdown_list_in_one_value_column_is_a_row_error(owner: Client, titles: bytes) -> None:
    shown = upload(owner, b"---\ntitle: " + titles + b"\n---", "a.md")
    assert "Tên: cần chữ, số hoặc danh sách chữ." in shown.content.decode()


@pytest.mark.parametrize("other", ["a.csv", "c.json", "a.md", "d.txt"])
def test_multiple_uploads_must_all_be_markdown(owner: Client, other: str) -> None:
    shown = upload_batch(owner, [("b.csv", b"A"), (other, b"B")])
    assert "Chọn một file .csv hoặc .json, hoặc một hay nhiều file .md." in shown.content.decode()


def test_admin_rejects_the_sum_of_markdown_upload_sizes(owner: Client) -> None:
    shown = upload_batch(owner, [("a.md", b"a" * 1048576), ("b.md", b"b" * 1048577)])
    assert "Các file quá lớn: tối đa 2 MB và 1.000 file mỗi lần." in shown.content.decode()
    assert SESSION not in owner.session


def test_admin_accepts_1000_markdown_files_and_rejects_1001(owner: Client) -> None:
    files = [(f"{number}.md", b"\xff") for number in range(1000)]
    within_limit = upload_batch(owner, files)
    assert within_limit.status_code == 200
    assert len(within_limit.context["preview"].rows) == 1000
    too_many = upload_batch(owner, [*files, ("extra.md", b"")])
    assert too_many.status_code == 400


def test_session_saves_every_file_and_expires_the_batch(owner: Client) -> None:
    shown = upload_batch(owner, [("b.md", b"# B"), ("a.MD", b"# A")])
    session = owner.session
    assert [
        (file["name"], base64.b64decode(file["b64"])) for file in session[SESSION]["files"]
    ] == [("b.md", b"# B"), ("a.MD", b"# A")]
    session[SESSION]["at"] = (clock.now() - timedelta(minutes=31)).isoformat()
    session.save()
    assert GONE in confirm(owner, shown, [1, 2]).content.decode()
    assert not Fiction.objects.exists()


def test_markdown_changed_data_requires_confirming_the_fresh_preview(owner: Client) -> None:
    shown = upload_batch(owner, [("b.md", b"# Khac"), ("a.md", b"# Sach")])
    make_fiction("Sach")
    changed = confirm(owner, shown, [1, 2])
    assert (
        "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện hay người mà file nhắc tới). "
        "Xem lại rồi bấm Nhập." in changed.content.decode()
    )
    assert not changed.context["preview"].rows[0].ticked
    assert Fiction.objects.count() == 1
    assert "Đã nhập 1 truyện, bỏ qua 1 dòng." in confirm(owner, changed, [2]).content.decode()


def test_markdown_film_uses_the_default_actor_role_for_empty_parentheses(owner: Client) -> None:
    shown = upload(owner, "---\nDiễn viên: Lê Hà ()\n---".encode(), "Phim.md", FILM)
    assert shown.context["preview"].error_count == 0
    assert "Đã nhập 1 phim." in confirm(owner, shown, [1], url=FILM).content.decode()
    credit = Credit.objects.get()
    assert credit.role == "actor"
    assert credit.character == ""


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("notes.csv", "Tiêu đề;tags;Yêu thích;Nội dung\nCà phê;Cổ Trang;true;Nội dung."),
        (
            "notes.json",
            '[{"title":"Cà phê","tags":["Cổ Trang"],"Yêu thích":true,"Nội dung":"Nội dung."}]',
        ),
    ],
)
def test_notes_imports_tabular_formats_through_services(
    owner: Client, name: str, data: str
) -> None:
    shown = upload(owner, data.encode(), name, NOTES)
    assert (
        "Đã nhập 1 ghi chú."
        in confirm(
            owner, shown, [shown.context["preview"].rows[0].number], url=NOTES
        ).content.decode()
    )
    note = Note.objects.get()
    assert (note.favorite, note.body, note.nsfw) == (True, "Nội dung.", False)
    found = reads.find_live_entries("Cà phê", kind=Note.entry_kind(), mode=PrivacyMode.PUBLIC)
    assert len(found) == 1
    assert [tag.name for tag in reads.list_entry_tags(note.pk, mode=PrivacyMode.PRIVATE)] == [
        "Cổ Trang"
    ]
    again = upload(owner, data.encode(), name, NOTES)
    row = again.context["preview"].rows[0]
    assert row.status == "exists"
    assert not row.ticked
    assert row.matches[0].entry_id == note.pk


def test_notes_reject_rating_heading(owner: Client) -> None:
    shown = upload(owner, "Tên,Điểm\nGhi chú,9".encode(), "notes.csv", NOTES)
    assert "Cột “Điểm” không có trong mẫu Ghi chú." in shown.content.decode()


def test_note_body_limit_counts_preserved_frontmatter(owner: Client) -> None:
    data = "---\nnguồn: thử\n---\n".encode() + b"x" * 200_000
    shown = upload(owner, data, "notes.md", NOTES)
    assert (
        "Nội dung: dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú." in shown.content.decode()
    )


def test_every_filename_and_file_content_is_bound_to_the_confirmed_preview(owner: Client) -> None:
    first = [("a.md", b"# A\nOld"), ("b.md", b"# B\nOld")]
    shown = upload_batch(owner, first)
    for changed in (
        [("a.md", b"# A\nOld"), ("b.md", b"# B\nNew")],
        [("a.md", b"# A\nOld"), ("c.md", b"# B\nOld")],
        list(reversed(first)),
    ):
        upload_batch(owner, changed)
        result = confirm(owner, shown, [1, 2])
        assert (
            "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện hay người mà file nhắc tới)."
            in result.content.decode()
        )
        assert not Fiction.objects.exists()


def test_import_page_and_template_include_progress_and_runs_for_stories_only(
    owner: Client,
) -> None:
    story_header = (
        owner.get(FICTION + "template.csv").content.decode("utf-8-sig").splitlines()[0].split(",")
    )
    assert story_header == [
        "Tên",
        "Tên khác",
        "Định dạng",
        "Quốc gia",
        "Ngôn ngữ gốc",
        "Năm",
        "Phát hành",
        "Trạng thái",
        "Tiến độ",
        "Lần đọc",
        "Số chương",
        "Tác giả",
        "Tag",
        "Điểm",
        "Yêu thích",
        "NSFW",
        "Nhận xét",
    ]
    story_page = owner.get(FICTION).content.decode()
    assert '<th scope="row">Tiến độ</th>' in story_page
    assert '<th scope="row">Lần đọc</th>' in story_page
    assert (
        "Các lần đã đọc, cách nhau bằng ;, mỗi lần ghi ngày kết thúc hoặc bắt đầu → kết thúc"
        in story_page
    )
    assert "2019; 03/2024 → 05/2024" in story_page

    film_header = (
        owner.get(FILM + "template.csv").content.decode("utf-8-sig").splitlines()[0].split(",")
    )
    assert film_header == [
        "Tên",
        "Tên khác",
        "Định dạng",
        "Hình thức",
        "Quốc gia",
        "Ngôn ngữ gốc",
        "Năm",
        "Phát hành",
        "Trạng thái",
        "Đạo diễn",
        "Diễn viên",
        "Người tham gia khác",
        "Chuyển thể từ",
        "Tag",
        "Điểm",
        "Yêu thích",
        "NSFW",
        "Nhận xét",
    ]
    film_page = owner.get(FILM).content.decode()
    assert "Tiến độ" not in film_page
    assert "Lần xem" not in film_page


def test_entry_marked_nsfw_mid_preview_is_omitted_and_confirm_shows_new_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    story = make_fiction("Tên ẩn CANARY-PRIVATE")
    vault.add_name(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        text="Tên khớp thử",
        language=NameLanguage.VI,
        primary=False,
        now=clock.now(),
    )
    public_owner = make_owner_client()  # PUBLIC mode: PIN closed
    real_names = reads.dedup_primary_names
    flipped = False

    def mark_before_names(entry_ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, str]:
        nonlocal flipped
        if not flipped:
            flipped = True
            vault.set_nsfw(story.pk, mode=PrivacyMode.PRIVATE, nsfw=True, now=clock.now())
        return real_names(entry_ids, mode=mode)

    monkeypatch.setattr(reads, "dedup_primary_names", mark_before_names)
    data = json.dumps([{"Tên": "Tên khớp thử"}], ensure_ascii=False).encode()
    shown = upload(public_owner, data, "match.json")
    assert flipped
    html = shown.content.decode()
    assert "CANARY-PRIVATE" not in html
    assert str(story.pk) not in html
    assert shown.context["preview"].rows[0].matches == []

    # Pressing "Nhập" refuses and shows a fresh preview with the NSFW dedup notice.
    again = confirm(public_owner, shown, [1])
    assert Fiction.objects.count() == 1
    refreshed = again.content.decode()
    assert "Dữ liệu đã đổi từ lúc xem trước" in refreshed
    assert reads.NSFW_EXACT_MESSAGE in refreshed
    assert "CANARY-PRIVATE" not in refreshed
