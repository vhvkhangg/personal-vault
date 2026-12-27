"""Opening pictures and reporting picture problems when Credential Manager cannot be read."""

from __future__ import annotations

import logging
from pathlib import Path

import keyring
import pytest

from apps.fiction.tests.factories import make_fiction
from apps.media import services
from apps.media.tests.factories import T0, drop_copies, picture_bytes, upload
from apps.sync import adapters
from apps.sync import services as sync
from apps.sync.tests.fakes import key_at
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

SENTINEL = "WIN-MEDIA-CRED-SECRET"
UNREADABLE_TEXT = (
    "Windows chưa cho đọc chìa khóa đã lưu trên máy này. Khởi động lại máy rồi thử lại."
)

pytestmark = pytest.mark.django_db


def _break_key_store(monkeypatch: pytest.MonkeyPatch, *, writes: list[str], secret: str) -> None:
    monkeypatch.setattr(adapters, "keys", adapters.CredentialManagerKeys())

    def fail_get(service: str, entry: str) -> str | None:
        raise RuntimeError(f"{SENTINEL} {secret}")

    def record_set(service: str, entry: str, value: str) -> None:
        writes.append(value)

    monkeypatch.setattr(keyring, "get_password", fail_get)
    monkeypatch.setattr(keyring, "set_password", record_set)


@pytest.mark.parametrize("cached", [True, False])
def test_opening_a_picture_works_with_key_files_when_key_store_is_unreadable(
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    cached: bool,
) -> None:
    story = make_fiction("Truyện có ảnh")
    original = picture_bytes()
    [row] = services.add_media(
        story.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=original)], now=T0
    )
    if not cached:
        drop_copies()

    writes: list[str] = []
    secret = key_at(30)
    _break_key_store(monkeypatch, writes=writes, secret=secret)

    with caplog.at_level(logging.DEBUG):
        assert services.picture_problem(row) is None
        assert services.read_picture(row.pk, mode=PrivacyMode.PRIVATE, small=False).data == original

    assert writes == []
    assert SENTINEL not in caplog.text
    assert secret not in caplog.text
    assert "AGE-SECRET-KEY-1" not in caplog.text


def test_picture_problem_and_api_report_unreadable_key_store_when_no_key_file(
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    story = make_fiction("Truyện không mở được ảnh")
    [row] = services.add_media(
        story.pk, mode=PrivacyMode.PRIVATE, files=[upload(data=picture_bytes())], now=T0
    )
    removed = list(drive.parent.glob("PV-Chia-khoa*.txt"))
    assert removed
    for key_file in removed:
        key_file.unlink()

    writes: list[str] = []
    secret = key_at(30)
    _break_key_store(monkeypatch, writes=writes, secret=secret)
    client = make_owner_client()

    with caplog.at_level(logging.DEBUG):
        assert services.picture_problem(row) == UNREADABLE_TEXT
        with pytest.raises(sync.KeyStoreUnreadable):
            services.read_picture(row.pk, mode=PrivacyMode.PRIVATE, small=False)
        response = client.get(f"/api/media/{row.pk}/file")
        assert response.status_code == 400
        assert response.json() == {"detail": UNREADABLE_TEXT}
        assert "AGE-SECRET-KEY-1" not in response.content.decode()

    assert writes == []
    assert SENTINEL not in caplog.text
    assert secret not in caplog.text
    assert "AGE-SECRET-KEY-1" not in caplog.text
