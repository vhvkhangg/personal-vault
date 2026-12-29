from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.media import errors, services
from apps.media.tests.factories import T0, drop_copies, picture_bytes, private_picture, upload
from apps.sync import services as sync
from apps.users import services as users
from apps.users.tests.test_privacy_http import FakeClock
from shared.privacy import PrivacyMode
from shared.sync_folder import write_sync_folder
from tests.helpers import make_owner_client, unlock

URL = "/api/media"
SECTION_URL = "/api/nsfw/media"
pytestmark = pytest.mark.django_db


def test_file_routes_and_listing_respect_mode_and_return_picture_headers(drive: Path) -> None:
    owner = make_owner_client()
    entry = make_fiction("Synthetic entry with a picture")
    hidden_entry = make_fiction("Synthetic CANARY-PRIVATE entry", nsfw=True)
    original = picture_bytes()
    [public] = services.add_media(
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=original)], now=T0
    )
    [hidden] = services.add_media(
        hidden_entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=private_picture())], now=T0
    )
    missing = uuid4()
    assert [row["id"] for row in owner.get(URL, {"entry": str(entry.pk)}).json()] == [
        str(public.pk)
    ]
    assert (
        owner.get(URL, {"entry": str(hidden_entry.pk)}).content
        == owner.get(URL, {"entry": str(missing)}).content
    )
    for suffix, mime, extension in (("file", "image/png", "png"), ("small", "image/webp", "webp")):
        response = owner.get(f"{URL}/{public.pk}/{suffix}")
        assert response.status_code == 200
        assert response["Content-Type"] == mime
        assert response["Content-Disposition"] == f'inline; filename="{public.pk}.{extension}"'
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "no-store" in response["Cache-Control"]
        absent = owner.get(f"{URL}/{missing}/{suffix}")
        unseen = owner.get(f"{URL}/{hidden.pk}/{suffix}")
        assert (unseen.status_code, unseen.content) == (404, absent.content)
    assert owner.get(f"{URL}/{public.pk}/file").content == original
    unlock(owner)
    assert len(owner.get(SECTION_URL, {"entry": str(hidden_entry.pk)}).json()) == 1
    assert b"CANARY-PRIVATE" in owner.get(f"{SECTION_URL}/{hidden.pk}/file").content
    assert owner.get(f"{SECTION_URL}/{hidden.pk}/small").status_code == 200
    for suffix in ("file", "small"):  # the normal path stays closed
        assert owner.get(f"{URL}/{hidden.pk}/{suffix}").status_code == 404


def test_multipart_errors_and_changes_without_the_pin(drive: Path) -> None:
    owner = make_owner_client()
    entry = make_fiction("Synthetic HTTP upload")
    hidden_entry = make_fiction("Synthetic CANARY-PRIVATE HTTP upload", nsfw=True)
    unlock(owner)
    assert owner.post(URL, {"entry": entry.pk}).json() == {
        "detail": errors.NoPicture.public_message
    }
    invalid = owner.post(URL, {"entry": entry.pk, "files": [upload("bad.jpg", data=b"fake")]})
    assert invalid.status_code == 400
    assert invalid.json() == {"detail": errors.NotAPicture.public_message, "file": "bad.jpg"}
    created = owner.post(
        URL, {"entry": entry.pk, "files": [upload(), upload(data=picture_bytes(color="blue"))]}
    )
    assert created.status_code == 201
    first, second = (row["id"] for row in created.json())
    [hidden] = owner.post(
        SECTION_URL, {"entry": hidden_entry.pk, "files": upload(data=private_picture())}
    ).json()
    owner.post("/api/privacy/lock")
    promoted = owner.patch(f"{URL}/{second}", {"is_primary": True}, content_type="application/json")
    assert promoted.status_code == 200
    assert promoted.json()["is_primary"]
    empty = owner.patch(f"{URL}/{second}", {}, content_type="application/json")
    assert empty.status_code == 200
    assert empty.json() == promoted.json()
    missing = uuid4()
    patch = {"is_primary": False}
    hidden_reply = owner.patch(f"{URL}/{hidden['id']}", patch, content_type="application/json")
    missing_reply = owner.patch(f"{URL}/{missing}", patch, content_type="application/json")
    assert (hidden_reply.status_code, hidden_reply.content) == (404, missing_reply.content)
    gone = owner.delete(f"{URL}/{hidden['id']}")
    assert (gone.status_code, gone.content) == (404, owner.delete(f"{URL}/{missing}").content)
    assert owner.delete(f"{URL}/{first}").status_code == 204
    unlock(owner)
    assert owner.delete(f"{URL}/{hidden['id']}").status_code == 404
    assert owner.delete(f"{SECTION_URL}/{hidden['id']}").status_code == 204


def test_a_picture_of_a_hidden_entry_is_no_duplicate_elsewhere(drive: Path) -> None:
    owner = make_owner_client()
    entry = make_fiction("Synthetic entry without pictures")
    hidden = make_fiction("Synthetic CANARY-PRIVATE entry with a picture", nsfw=True)
    data = private_picture()
    services.add_media(hidden.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=data)], now=T0)

    added = owner.post(URL, {"entry": entry.pk, "files": upload(data=data)})
    assert added.status_code == 201
    assert added.json()[0]["is_primary"] is True
    repeated = owner.post(URL, {"entry": entry.pk, "files": upload("retry.png", data=data)})
    assert (repeated.status_code, repeated.json()) == (
        400,
        {"detail": errors.DuplicatePicture.public_message, "file": "retry.png"},
    )
    assert owner.get(URL, {"entry": str(entry.pk)}).json() == added.json()


@pytest.mark.parametrize("url", [URL, SECTION_URL])
def test_large_multipart_request_is_refused_before_parsing(url: str) -> None:
    owner = make_owner_client()
    unlock(owner)
    response = owner.post(url, {}, CONTENT_LENGTH=str(200 * 1024**2 + 1))
    assert response.status_code == 400
    assert response.json() == {"detail": errors.UploadTooLarge.public_message}


def test_upload_and_picture_requests_report_setup_and_missing_file(
    drive: Path, settings: Any
) -> None:
    owner = make_owner_client()
    unlock(owner)
    entry = make_fiction("Synthetic unconfigured folder")
    [image] = services.add_media(entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()], now=T0)
    original = drive / services.original_path(image)
    original.unlink()
    drop_copies()
    response = owner.get(f"{URL}/{image.pk}/file")
    assert (response.status_code, response.json()) == (
        404,
        {"detail": errors.MediaFileMissing.public_message},
    )
    settings.SYNC_DIR = None
    for response in (
        owner.get(f"{URL}/{image.pk}/small"),
        owner.post(URL, {"entry": entry.pk, "files": upload(data=private_picture())}),
    ):
        assert (response.status_code, response.json()) == (
            400,
            {"detail": sync.NoSyncFolder.public_message},
        )


def test_a_gone_sync_folder_answers_the_folder_error_and_is_not_made_again(
    drive: Path, settings: Any, tmp_path: Path
) -> None:
    owner = make_owner_client()
    unlock(owner)
    entry = make_fiction("Synthetic entry with a gone folder")
    [image] = services.add_media(entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()], now=T0)
    settings.SYNC_DIR = None
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    write_sync_folder(settings.DATA_DIR, tmp_path / "gone")
    folder_error = (400, {"detail": "Không đọc hoặc ghi được thư mục đồng bộ."})
    for response in (
        owner.get(f"{URL}/{image.pk}/small"),
        owner.get(f"{URL}/{image.pk}/file"),
        owner.post(URL, {"entry": entry.pk, "files": upload(data=private_picture())}),
    ):
        assert (response.status_code, response.json()) == folder_error
    assert folder_error[1]["detail"] in owner.get("/admin/media/media/").content.decode()
    assert not (tmp_path / "gone").exists()


def test_upload_requires_session_and_csrf() -> None:
    assert Client().get(URL, {"entry": str(uuid4())}).status_code == 401
    owner = make_owner_client()
    verified = Client(enforce_csrf_checks=True)
    verified.cookies = owner.cookies
    assert verified.post(URL, {"entry": uuid4(), "files": upload()}).status_code == 403


def test_loading_thumbnail_does_not_extend_private_mode(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(users.clock.now())
    monkeypatch.setattr(users, "clock", clock)
    owner = make_owner_client()
    unlock(owner)
    entry = make_fiction("Synthetic entry with idle CANARY-PRIVATE picture", nsfw=True)
    [row] = services.add_media(
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=private_picture())]
    )
    url = f"{SECTION_URL}/{row.pk}/small"
    clock.current += timedelta(minutes=9)
    assert owner.get(url).status_code == 200
    clock.current += timedelta(minutes=2)
    assert owner.get(url).status_code == 403


@pytest.mark.parametrize("kind", ["file", "small"])
def test_private_document_navigation_redirects_to_admin_before_reading_bytes(
    drive: Path, kind: str
) -> None:
    owner = make_owner_client()
    normal_entry = make_fiction("Synthetic normal picture entry")
    hidden_entry = make_fiction("Synthetic hidden CANARY-PRIVATE entry", nsfw=True)
    [normal] = services.add_media(
        normal_entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()], now=T0
    )
    [hidden] = services.add_media(
        hidden_entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=private_picture())], now=T0
    )
    missing_id = uuid4()

    # Without the PIN: nothing changes on /api/media/ for any Sec-Fetch-Dest value.
    for headers in (
        {},
        {"Sec-Fetch-Dest": "document"},
        {"Sec-Fetch-Dest": "image"},
        {"Sec-Fetch-Dest": "empty"},
    ):
        assert owner.get(f"{URL}/{normal.pk}/{kind}", headers=headers).status_code == 200
        assert owner.get(f"{URL}/{hidden.pk}/{kind}", headers=headers).status_code == 404
        assert owner.get(f"{URL}/{missing_id}/{kind}", headers=headers).status_code == 404
        assert owner.get(f"{SECTION_URL}/{hidden.pk}/{kind}", headers=headers).status_code == 403

    # With the PIN: /api/media/ (PUBLIC) still serves bytes; /api/nsfw/media/ (PRIVATE) redirects
    # document requests to the admin page before any byte is read.
    unlock(owner)
    assert (
        owner.get(f"{URL}/{normal.pk}/{kind}", headers={"Sec-Fetch-Dest": "document"}).status_code
        == 200
    )
    assert (
        owner.get(f"{URL}/{hidden.pk}/{kind}", headers={"Sec-Fetch-Dest": "document"}).status_code
        == 404
    )

    for headers in ({}, {"Sec-Fetch-Dest": "image"}, {"Sec-Fetch-Dest": "empty"}):
        assert owner.get(f"{SECTION_URL}/{normal.pk}/{kind}", headers=headers).status_code == 200
        assert owner.get(f"{SECTION_URL}/{hidden.pk}/{kind}", headers=headers).status_code == 200

    # Delete the sealed files and local copies so any attempt to read bytes would fail 404.
    (drive / services.original_path(hidden)).unlink()
    (drive / services.small_path(hidden)).unlink()
    drop_copies()

    for image in (normal, hidden):
        redirected = owner.get(
            f"{SECTION_URL}/{image.pk}/{kind}", headers={"Sec-Fetch-Dest": "document"}
        )
        assert redirected.status_code == 302
        assert redirected["Location"] == f"/admin/media/media/{image.pk}/change/"
    assert (
        owner.get(
            f"{SECTION_URL}/{missing_id}/{kind}", headers={"Sec-Fetch-Dest": "document"}
        ).status_code
        == 404
    )


def test_api_caption_on_add_list_patch_validation_and_privacy(drive: Path) -> None:
    from apps.media.models import Media
    from apps.vault.models import SyncChange

    owner = make_owner_client()
    entry = make_fiction("Synthetic HTTP caption entry")
    hidden_entry = make_fiction("Synthetic CANARY-PRIVATE HTTP caption", nsfw=True)
    unlock(owner)
    [hidden] = services.add_media(
        hidden_entry.pk,
        mode=PrivacyMode.PRIVATE,
        files=[upload(data=private_picture())],
        caption="Chú thích CANARY-PRIVATE",
        now=T0,
    )
    owner.post("/api/privacy/lock")

    # POST with > 300 chars fails with 400 and writes nothing.
    too_long = owner.post(URL, {"entry": entry.pk, "files": upload(), "caption": "a" * 301})
    assert (too_long.status_code, too_long.json()) == (
        400,
        {"detail": errors.CaptionTooLong.public_message},
    )
    assert Media.objects.filter(entry=entry).count() == 0

    # POST with caption cleans whitespace and returns it on both POST and GET list.
    created = owner.post(
        URL,
        {
            "entry": entry.pk,
            "files": [upload(), upload("b.png", data=picture_bytes(color="blue"))],
            "caption": "  Bàn\ncạnh  cửa sổ ",
        },
    )
    assert created.status_code == 201
    rows = created.json()
    assert [row["caption"] for row in rows] == ["Bàn cạnh cửa sổ", "Bàn cạnh cửa sổ"]
    assert owner.get(URL, {"entry": str(entry.pk)}).json() == rows

    pic_id = rows[1]["id"]
    detail = f"{URL}/{pic_id}"

    # PATCH caption only, then both, then empty {} (200 with no write).
    edited = owner.patch(detail, {"caption": "Góc  nắng"}, content_type="application/json")
    assert edited.status_code == 200
    assert (edited.json()["caption"], edited.json()["is_primary"]) == ("Góc nắng", False)

    both = owner.patch(
        detail,
        {"is_primary": True, "caption": "Mặt tiền quán"},
        content_type="application/json",
    )
    assert both.status_code == 200
    assert (both.json()["caption"], both.json()["is_primary"]) == ("Mặt tiền quán", True)

    changes_before = SyncChange.objects.count()
    noop = owner.patch(detail, {}, content_type="application/json")
    assert (noop.status_code, noop.json()) == (200, both.json())
    assert SyncChange.objects.count() == changes_before

    # Null, wrong type, unknown key and 301 chars are refused with nothing written.
    for payload in (
        {"caption": None},
        {"is_primary": None},
        {"caption": 123},
        {"is_primary": 1},
        {"unknown": "x"},
    ):
        refused = owner.patch(detail, payload, content_type="application/json")
        assert refused.status_code in (400, 422)
    long_patch = owner.patch(detail, {"caption": "x" * 301}, content_type="application/json")
    assert (long_patch.status_code, long_patch.json()) == (
        400,
        {"detail": errors.CaptionTooLong.public_message},
    )
    assert SyncChange.objects.count() == changes_before
    assert Media.objects.get(pk=pic_id).caption == "Mặt tiền quán"

    # Patching an NSFW picture without the PIN is 404 with the same body as an unknown id.
    missing = uuid4()
    hidden_res = owner.patch(
        f"{URL}/{hidden.pk}", {"caption": "Đổi"}, content_type="application/json"
    )
    missing_res = owner.patch(
        f"{URL}/{missing}", {"caption": "Đổi"}, content_type="application/json"
    )
    assert (hidden_res.status_code, hidden_res.content) == (404, missing_res.content)
    hidden.refresh_from_db()
    assert hidden.caption == "Chú thích CANARY-PRIVATE"
