from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from apps.sync import adapters, services
from apps.sync.tests.fakes import FakeCipher, FakeKeys

T0 = datetime(2026, 12, 14, 3, 5, tzinfo=UTC)
TEST_KEY = "pv1-20261214030500-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def bind_drive(settings: Any, folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point `SYNC_DIR` and the fake sync adapters at `folder` (made here: no writer makes
    it) without writing to the DB."""
    folder.mkdir(exist_ok=True)
    settings.SYNC_DIR = folder
    fake_keys = FakeKeys()
    fake_keys.set(TEST_KEY)
    monkeypatch.setattr(adapters, "keys", fake_keys)
    monkeypatch.setattr(adapters, "cipher", FakeCipher())
    return folder / "PV-Media"


def configure_drive(settings: Any, folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    media_dir = bind_drive(settings, folder, monkeypatch)
    services.set_machine_name("laptop")
    return media_dir


def picture_bytes(
    format: str = "PNG", *, size: tuple[int, int] = (24, 18), color: str = "red", **options: Any
) -> bytes:
    result = BytesIO()
    with Image.new("RGB", size, color=color) as image:
        image.save(result, format=format, **options)
    return result.getvalue()


def private_picture(*, color: str = "red") -> bytes:
    info = PngInfo()
    info.add_text("Comment", "CANARY-PRIVATE")
    return picture_bytes(color=color, pnginfo=info)


def mpo_picture() -> bytes:
    result = BytesIO()
    with (
        Image.new("RGB", (24, 18), color="red") as first,
        Image.new("RGB", (24, 18), color="blue") as second,
    ):
        first.save(result, format="MPO", save_all=True, append_images=[second])
    return result.getvalue()


def upload(name: str = "example.png", *, data: bytes | None = None) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, picture_bytes() if data is None else data)
