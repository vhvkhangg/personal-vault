from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.media import errors, services
from apps.media.models import MediaKey
from apps.media.tests.factories import T0, drop_copies, picture_bytes, private_picture, upload
from apps.sync import services as sync
from apps.users import services as users
from apps.users.tests.test_privacy_http import FakeClock
from shared.privacy import PrivacyMode
from shared.sealing import new_identity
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
    assert empty.status_code == 422  # whether it is the main picture is all there is to change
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


@pytest.mark.parametrize("with_pin", [False, True])
@pytest.mark.parametrize("kept", [True, False])
@pytest.mark.parametrize("reference", ["empty", "hidden", "visible", "visible-match"])
def test_an_upload_without_the_key_file_works_the_same_with_and_without_the_pin(
    drive: Path, reference: str, kept: bool, with_pin: bool
) -> None:
    """Without the file: the kept copy is put back; a key some picture names has to come
    from Drive; else a new key is made."""
    owner = make_owner_client()
    if with_pin:
        unlock(owner)
    target = make_fiction("Synthetic upload target")
    key_file = drive / services.key_path(sync.machine_key_id())
    submitted = private_picture()
    if reference != "empty":
        same_entry = reference.endswith("-match")
        other = (
            target
            if same_entry
            else make_fiction(
                "Synthetic CANARY-PRIVATE entry with a key reference", nsfw=reference == "hidden"
            )
        )
        data = submitted if same_entry else private_picture(color="blue")
        services.add_media(other.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=data)], now=T0)
        key_file.unlink()  # Drive has the encrypted images, but the key file is absent.
    MediaKey.objects.all().delete()
    if kept:
        identity = new_identity().encode("ascii")
        MediaKey.objects.create(
            key=sync.machine_key_id(), sealed=sync.seal_secret(identity), kept_at=T0
        )
    rows = list(MediaKey.objects.values())
    before = {path: path.read_bytes() for path in drive.rglob("*.age")}
    listing = owner.get(URL, {"entry": str(target.pk)}).json()

    response = owner.post(URL, {"entry": target.pk, "files": upload(data=submitted)})

    if reference != "visible-match" and (kept or reference == "empty"):
        assert response.status_code == 201
        [key] = MediaKey.objects.all()
        assert key_file.read_bytes() == bytes(key.sealed)
        assert not kept or list(MediaKey.objects.values()) == rows
        [picture] = response.json()
        assert owner.get(f"{URL}/{picture['id']}/file").content == submitted
        return
    assert (response.status_code, response.json()) == (
        (400, {"detail": errors.DuplicatePicture.public_message, "file": "example.png"})
        if reference == "visible-match"
        else (404, {"detail": "Ảnh chưa tải về máy này. Hãy chờ Google Drive tải xong."})
    )
    assert not key_file.exists()
    assert list(MediaKey.objects.values()) == rows
    assert {path: path.read_bytes() for path in drive.rglob("*.age")} == before
    assert owner.get(URL, {"entry": str(target.pk)}).json() == listing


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
