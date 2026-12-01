"""Shared sync fixtures: a fake key store and a temporary sync folder, so tests never
touch the real Credential Manager or the real Google Drive folder."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.sync import adapters
from apps.sync.tests.fakes import FakeKeys


@pytest.fixture
def keys() -> Iterator[FakeKeys]:
    fake, real = FakeKeys(), adapters.keys
    adapters.keys = fake
    yield fake
    adapters.keys = real


@pytest.fixture
def drive(tmp_path: Path, settings: Settings) -> Path:
    """A stand-in for the Drive folder; returns `PV-Sync` inside it."""
    settings.SYNC_DIR = tmp_path / "drive"
    return tmp_path / "drive" / adapters.FOLDER_NAME
