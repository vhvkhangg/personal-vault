"""Shared sync fixtures: a fake key store, a fast fake cipher and a temporary sync folder,
so tests never touch the real Credential Manager or the real Google Drive folder."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.sync import adapters
from apps.sync.tests.fakes import FakeCipher, FakeKeys

# The cipher the app ships with, taken before any test replaces it: `real_cipher` puts
# this very object back, so a change to the default is tested, not a fresh AgeCipher.
PRODUCTION_CIPHER = adapters.cipher


@pytest.fixture
def keys() -> Iterator[FakeKeys]:
    fake, real = FakeKeys(), adapters.keys
    adapters.keys = fake
    yield fake
    adapters.keys = real


@pytest.fixture(autouse=True)
def fast_cipher(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every sync test uses the fake cipher unless it asks for `real_cipher`."""
    monkeypatch.setattr(adapters, "cipher", FakeCipher())


@pytest.fixture
def real_cipher(fast_cipher: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's own age cipher, for tests about the sealed file and the passphrase."""
    assert isinstance(PRODUCTION_CIPHER, adapters.AgeCipher)
    monkeypatch.setattr(adapters, "cipher", PRODUCTION_CIPHER)


@pytest.fixture
def drive(tmp_path: Path, settings: Settings) -> Path:
    """A stand-in for the Drive folder; returns `PV-Sync` inside it."""
    settings.SYNC_DIR = tmp_path / "drive"
    return tmp_path / "drive" / adapters.FOLDER_NAME
