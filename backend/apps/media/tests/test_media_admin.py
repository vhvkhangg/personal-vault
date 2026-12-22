from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from django.test import Client

from apps.collection.tests.factories import make_collection
from apps.fiction.tests.factories import make_fiction
from apps.media import errors, services
from apps.media.models import Media
from apps.media.tests.factories import T0, drop_copies, picture_bytes, private_picture, upload
from apps.sync import services as sync
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client, unlock

LIST = "/admin/media/media/"
ADD = f"{LIST}add/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Client:
    class Clock:
        def now(self) -> datetime:
            return T0

    monkeypatch.setattr(vault, "clock", Clock())
    client = make_owner_client()
    unlock(client)
    return client


def test_admin_adds_poster_then_adds_batch_and_can_change_or_delete(
    owner: Client, drive: Path
) -> None:
    story = make_fiction("Truyện A")
    collection = make_collection("Bộ B")
    add_page = owner.get(ADD).content.decode()
    assert add_page.index("Bộ B (Bộ sưu tập)</option>") < add_page.index(
        "Truyện A (Truyện)</option>"
    )
    assert "multiple" in add_page
    assert "Tệp ảnh" in add_page
    poster = upload("poster.jpg", data=picture_bytes("JPEG", size=(1200, 1800)))
    response = owner.post(ADD, {"entry": story.pk, "pictures": poster}, follow=True)
    first = Media.objects.get()
    html = response.content.decode()
    for text in (
        "Đã thêm 1 ảnh.",
        "Truyện A (Truyện)",
        "1200 \N{MULTIPLICATION SIGN} 1800",
        "14/12/2026 10:05",
        f"/api/media/{first.pk}/small",
    ):
        assert text in html
    response = owner.post(
        ADD,
        {
            "entry": collection.pk,
            "pictures": [
                upload(),
                upload(data=picture_bytes(color="blue")),
                upload(data=private_picture()),
            ],
        },
        follow=True,
    )
    assert "Đã thêm 3 ảnh." in response.content.decode()
    one, two, three = Media.objects.filter(entry=collection).order_by("id")
    assert one.is_primary
    assert not two.is_primary
    assert not three.is_primary
    two_url = f"{LIST}{two.pk}/change/"
    three_url = f"{LIST}{three.pk}/change/"
    assert (
        owner.post(two_url, {**change_token(owner, two_url), "is_primary": "on"}).status_code == 302
    )
    assert (
        owner.post(three_url, {**change_token(owner, three_url), "is_private": "on"}).status_code
        == 302
    )
    one.refresh_from_db()
    two.refresh_from_db()
    three.refresh_from_db()
    assert not one.is_primary
    assert two.is_primary
    assert three.is_private
    assert owner.post(f"{LIST}{one.pk}/delete/", {"post": "yes"}).status_code == 302
    assert not Media.objects.filter(pk=one.pk).exists()
    assert (drive / services.original_path(one)).is_file()


def test_admin_shows_file_errors_and_rejects_private_primary(owner: Client, drive: Path) -> None:
    entry = make_fiction("Rejected synthetic upload")
    result = owner.post(
        ADD, {"entry": entry.pk, "pictures": [upload(), upload("fake.jpg", data=b"bad")]}
    )
    assert f"fake.jpg: {errors.NotAPicture.public_message}" in result.content.decode()
    assert not Media.objects.exists()
    for files, error in (
        ([], errors.NoPicture),
        ([upload() for _ in range(11)], errors.TooManyFiles),
    ):
        assert (
            error.public_message
            in owner.post(ADD, {"entry": entry.pk, "pictures": files}).content.decode()
        )
    [_, row] = services.add_media(
        entry.pk,
        mode=PrivacyMode.PRIVATE,
        files=[upload(), upload(data=private_picture())],
        private=False,
    )
    row_url = f"{LIST}{row.pk}/change/"
    result = owner.post(
        row_url, {**change_token(owner, row_url), "is_primary": "on", "is_private": "on"}
    )
    assert list(result.context["adminform"].form.non_field_errors()) == [
        errors.PrivateNotPrimary.public_message
    ]
    row.refresh_from_db()
    assert (row.is_primary, row.is_private) == (False, False)


def test_admin_shows_missing_picture_and_setup_messages(
    owner: Client, drive: Path, settings: Any
) -> None:
    entry = make_fiction("Synthetic entry with offline picture")
    [row] = services.add_media(entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()], private=False)
    small = drive / services.small_path(row)
    encrypted = small.read_bytes()
    small.unlink()
    drop_copies()
    assert errors.MediaFileMissing.public_message in owner.get(LIST).content.decode()
    small.write_bytes(encrypted)
    assert f"/api/media/{row.pk}/small" in owner.get(LIST).content.decode()
    settings.SYNC_DIR = None
    assert f"/api/media/{row.pk}/small" in owner.get(LIST).content.decode()  # kept by the view
    drop_copies()
    assert sync.NoSyncFolder.public_message in owner.get(LIST).content.decode()
    form = owner.post(ADD, {"entry": entry.pk, "pictures": upload(data=private_picture())})
    assert sync.NoSyncFolder.public_message in form.content.decode()


def test_admin_large_request_returns_to_form_without_parsing_files(owner: Client) -> None:
    result = owner.post(ADD, {}, CONTENT_LENGTH=str(200 * 1024**2 + 1), follow=True)
    assert result.status_code == 200
    assert errors.UploadTooLarge.public_message in result.content.decode()


def test_admin_add_form_includes_the_limits_for_a_browser_upload_check(owner: Client) -> None:
    response = owner.get(ADD)
    page = response.content.decode()
    assert f'data-max-files="{services.MAX_UPLOAD_FILES}"' in page
    assert f'data-max-bytes="{services.MAX_UPLOAD_SIZE}"' in page
    assert errors.TooManyFiles.public_message in page


def test_admin_marking_the_main_image_private_clears_its_preselected_primary_checkbox(
    owner: Client, drive: Path
) -> None:
    entry = make_fiction("Synthetic poster to hide")
    [row] = services.add_media(
        entry.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=private_picture())], private=False
    )
    assert row.is_primary
    url = f"{LIST}{row.pk}/change/"
    response = owner.post(url, {**change_token(owner, url), "is_primary": "on", "is_private": "on"})
    assert response.status_code == 302
    row.refresh_from_db()
    assert (row.is_primary, row.is_private) == (False, True)
