from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, services
from apps.media.models import MediaKey
from apps.media.tests.factories import T0, drop_copies, picture_bytes, private_picture, upload
from apps.sync import services as sync
from apps.users import services as users
from apps.users.tests.test_privacy_http import FakeClock
from apps.vault import services as vault
from apps.vault.selectors import PRIVATE_EXACT_MESSAGE
from shared.privacy import PrivacyMode
from shared.sync_folder import write_sync_folder
from tests.helpers import make_owner_client, unlock

URL = "/api/media"
pytestmark = pytest.mark.django_db


def test_file_routes_and_listing_respect_mode_and_return_picture_headers(drive: Path) -> None:
    owner = make_owner_client()
    entry = make_fiction("Synthetic entry with public and private pictures")
    hidden_entry = make_fiction("Synthetic CANARY-PRIVATE entry", nsfw=True)
    original = picture_bytes()
    [public] = services.add_media(
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=original)], private=False, now=T0
    )
    [private] = services.add_media(
        entry.pk,
        mode=PrivacyMode.PRIVATE,
        files=[upload(data=private_picture())],
        private=True,
        now=T0,
    )
    [hidden] = services.add_media(
        hidden_entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=private_picture())],
        private=False, now=T0,
    )  # fmt: skip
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
        for row in (private, hidden):
            unseen = owner.get(f"{URL}/{row.pk}/{suffix}")
            assert (unseen.status_code, unseen.content) == (404, absent.content)
    assert owner.get(f"{URL}/{public.pk}/file").content == original
    unlock(owner)
    assert len(owner.get(URL, {"entry": str(entry.pk)}).json()) == 2
    assert b"CANARY-PRIVATE" in owner.get(f"{URL}/{private.pk}/file").content
    assert owner.get(f"{URL}/{hidden.pk}/small").status_code == 200


def test_multipart_errors_and_public_hide_answer(drive: Path) -> None:
    owner = make_owner_client()
    entry = make_fiction("Synthetic HTTP upload")
    refused = owner.post(URL, {"entry": entry.pk, "private": "true", "files": upload()})
    assert (refused.status_code, refused.json()) == (
        400, {"detail": vault.PrivateRecordNeedsPrivateMode.public_message}
    )  # fmt: skip
    unlock(owner)
    assert owner.post(URL, {"entry": entry.pk}).json() == {
        "detail": errors.NoPicture.public_message
    }
    invalid = owner.post(URL, {"entry": entry.pk, "files": [upload("bad.jpg", data=b"fake")]})
    assert invalid.status_code == 400
    assert invalid.json() == {"detail": errors.NotAPicture.public_message, "file": "bad.jpg"}
    created = owner.post(
        URL, {"entry": entry.pk, "files": [upload(), upload(data=private_picture())]}
    )
    assert created.status_code == 201
    first, second = (row["id"] for row in created.json())
    assert (
        owner.patch(
            f"{URL}/{second}",
            {"is_primary": True, "is_private": True},
            content_type="application/json",
        ).status_code
        == 400
    )
    owner.post("/api/privacy/lock")
    promoted = owner.patch(f"{URL}/{second}", {"is_primary": True}, content_type="application/json")
    assert promoted.status_code == 200
    assert promoted.json()["is_primary"]
    hidden = owner.patch(f"{URL}/{second}", {"is_private": True}, content_type="application/json")
    assert (hidden.status_code, hidden.content) == (204, b"")
    missing = uuid4()
    patch = {"is_private": False}
    private_reply = owner.patch(f"{URL}/{second}", patch, content_type="application/json")
    missing_reply = owner.patch(f"{URL}/{missing}", patch, content_type="application/json")
    assert (private_reply.status_code, private_reply.content) == (404, missing_reply.content)
    assert owner.delete(f"{URL}/{second}").content == owner.delete(f"{URL}/{missing}").content
    assert owner.delete(f"{URL}/{first}").status_code == 204
    unlock(owner)
    assert owner.delete(f"{URL}/{second}").status_code == 204


def test_public_upload_uses_different_messages_for_visible_and_hidden_duplicates(
    drive: Path,
) -> None:
    owner = make_owner_client()
    entry = make_fiction("Synthetic entry with a hidden picture")
    other = make_fiction("Synthetic entry without pictures")
    hidden_data = private_picture()
    services.add_media(
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=hidden_data)], private=True, now=T0
    )

    added = owner.post(URL, {"entry": entry.pk, "files": upload()})
    assert added.status_code == 201
    assert added.json()[0]["is_primary"] is True
    assert added.json()[0]["is_private"] is False
    for data, message in (
        (hidden_data, PRIVATE_EXACT_MESSAGE),
        (picture_bytes(), errors.DuplicatePicture.public_message),
    ):
        repeated = owner.post(URL, {"entry": entry.pk, "files": upload("retry.png", data=data)})
        assert (repeated.status_code, repeated.json()) == (
            400,
            {"detail": message, "file": "retry.png"},
        )
    assert owner.get(URL, {"entry": str(entry.pk)}).json() == added.json()
    accepted_elsewhere = owner.post(URL, {"entry": other.pk, "files": upload(data=hidden_data)})
    assert accepted_elsewhere.status_code == 201


@pytest.mark.parametrize("kept", [True, False])
@pytest.mark.parametrize(
    "reference", ["empty", "hidden", "visible", "hidden-match", "visible-match"]
)
def test_public_upload_with_missing_key_answers_the_same_whatever_names_or_keeps_it(
    drive: Path, reference: str, kept: bool
) -> None:
    owner = make_owner_client()
    target = make_fiction("Synthetic upload target")
    key_file = drive / services.key_path(sync.machine_key_id())
    submitted = private_picture()
    if reference != "empty":
        same_entry = reference.endswith("-match")
        other = target if same_entry else make_fiction("Synthetic entry with a key reference")
        data = submitted if same_entry else private_picture(color="blue")
        services.add_media(
            other.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=data)],
            private=reference.startswith("hidden"),
            now=T0,
        )
        key_file.unlink()  # Drive has the encrypted images, but the key file is absent.
    MediaKey.objects.all().delete()
    if kept:
        identity = adapters.key_cipher.new_identity().encode("ascii")
        MediaKey.objects.create(
            key=sync.machine_key_id(), sealed=sync.seal_secret(identity), kept_at=T0
        )
    rows = list(MediaKey.objects.values())
    before = {path: path.read_bytes() for path in drive.rglob("*.age")}
    listing = owner.get(URL, {"entry": str(target.pk)}).json()

    response = owner.post(URL, {"entry": target.pk, "files": upload(data=submitted)})

    assert response.status_code == 400
    assert response.json() == {
        "detail": (
            "Máy này chưa có khóa ảnh: mở khóa chế độ riêng tư (PIN) để thêm ảnh đầu tiên, "
            "hoặc chờ Google Drive tải khóa về."
        )
    }
    assert not key_file.exists()
    assert list(MediaKey.objects.values()) == rows
    assert {path: path.read_bytes() for path in drive.rglob("*.age")} == before
    assert owner.get(URL, {"entry": str(target.pk)}).json() == listing


def test_large_multipart_request_is_refused_before_parsing() -> None:
    owner = make_owner_client()
    unlock(owner)
    response = owner.post(URL, {}, CONTENT_LENGTH=str(200 * 1024**2 + 1))
    assert response.status_code == 400
    assert response.json() == {"detail": errors.UploadTooLarge.public_message}


def test_upload_and_picture_requests_report_setup_and_missing_file(
    drive: Path, settings: Any
) -> None:
    owner = make_owner_client()
    unlock(owner)
    entry = make_fiction("Synthetic unconfigured folder")
    [image] = services.add_media(
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()], private=False, now=T0
    )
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
    [image] = services.add_media(
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()], private=False, now=T0
    )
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
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=private_picture())], private=True
    )
    url = f"{URL}/{row.pk}/small"
    clock.current += timedelta(minutes=9)
    assert owner.get(url).status_code == 200
    clock.current += timedelta(minutes=2)
    assert owner.get(url).status_code == 404
