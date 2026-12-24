"""Shared sync fixtures: a fake key store, a fast fake cipher and a temporary sync folder,
so tests never touch the real Credential Manager or the real Google Drive folder."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from pytest_django.fixtures import Settings

from apps.sync import adapters
from apps.sync.tests.fakes import FakeCipher, FakeDriveFinder, FakeKeys, FakePower

# The cipher and database copy the app ships with, taken before any test replaces them:
# `real_cipher` puts this very object back, so a change to the default is tested.
PRODUCTION_CIPHER = adapters.cipher
PRODUCTION_DATABASE_COPY = adapters.database_copy


class SerializeCopy:
    """Fake `DatabaseCopy` for tests wrapped in a transaction (where `VACUUM INTO`
    cannot run): `serialize()` sees the open transaction."""

    def copy_to(self, path: Path) -> None:
        connection.ensure_connection()
        assert connection.connection is not None
        path.write_bytes(connection.connection.serialize())

    def is_intact(self, path: Path) -> bool:
        return PRODUCTION_DATABASE_COPY.is_intact(path)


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


@pytest.fixture(autouse=True)
def fake_power(monkeypatch: pytest.MonkeyPatch) -> FakePower:
    """Keep proposed machine names deterministic across laptop and desktop dev machines."""
    fake = FakePower(battery=False)
    monkeypatch.setattr(adapters, "power", fake)
    return fake


@pytest.fixture(autouse=True)
def transaction_database_copy(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use `serialize()` inside pytest-django's test transactions, where `VACUUM INTO`
    cannot run; `transaction=True` tests keep the real `SqliteCopy`."""
    marker = request.node.get_closest_marker("django_db")
    in_transaction = (
        (marker is not None and not marker.kwargs.get("transaction", False))
        or "db" in request.fixturenames
    ) and "transactional_db" not in request.fixturenames
    if in_transaction:
        monkeypatch.setattr(adapters, "database_copy", SerializeCopy())


@pytest.fixture
def real_cipher(fast_cipher: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's own age cipher, for tests about the sealed file and the passphrase."""
    assert isinstance(PRODUCTION_CIPHER, adapters.AgeCipher)
    monkeypatch.setattr(adapters, "cipher", PRODUCTION_CIPHER)


@pytest.fixture
def drive(tmp_path: Path, settings: Settings) -> Path:
    """A stand-in for the Drive folder, already made: no writer makes it. Returns `PV-Sync`
    inside it, not made yet."""
    staging = tmp_path / "staging"
    staging.mkdir()
    settings.DATA_DIR = staging
    settings.SYNC_DIR = tmp_path / "drive"
    settings.SYNC_DIR.mkdir()
    return tmp_path / "drive" / adapters.FOLDER_NAME


@pytest.fixture
def without_test_app() -> Iterator[None]:
    """The test database without the applied migrations of the test-only app `canarytest`: a child
    with other settings does not know them and calls the database one of a newer app. They come
    back afterwards, since every test of this process shares the database; its tables stay. The
    test itself carries the `django_db` mark."""
    test_app = MigrationRecorder.Migration.objects.filter(app="canarytest")
    rows = list(test_app)
    assert rows
    test_app.delete()
    yield
    MigrationRecorder.Migration.objects.bulk_create(rows)


@pytest.fixture
def google(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A computer in real use: the app keeps the folder itself (no fixed `SYNC_DIR`), has its
    own data dir, and finds Google Drive. Returns the folder it proposes, not made yet."""
    settings.SYNC_DIR = None
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    my_drive = tmp_path / "g" / "My Drive"
    my_drive.mkdir(parents=True)
    proposed = my_drive / "PersonalVault"
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder(proposed))
    return proposed
