"""When this machine's name and folder may still change (docs/modules/sync.md → Turning on
from the page (S5b)): until it is settled in the folder, by a bundle of its own or by its
identity file, whatever its database says it sent."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from shutil import copytree, rmtree
from uuid import UUID, uuid4

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import services as media
from apps.media.tests.factories import upload
from apps.sync import adapters, bundle, services
from apps.sync.models import Machine, ReceivedBundle
from apps.sync.tests.fakes import FakeKeys, key_at, make_unreadable
from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode
from shared.sync_folder import read_sync_folder
from tests.helpers import make_owner_client, unlock

NOW = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)
PAGE = "/admin/sync/machine/"
LOCKED = "Tên máy này đã nằm trong thư mục đồng bộ nên không đổi được nữa."
NOT_HERE = "Không có dữ liệu đồng bộ của máy này."

pytestmark = pytest.mark.django_db


@pytest.fixture
def on(keys: FakeKeys, google: Path) -> Path:
    services.turn_on(name="desktop", now=NOW)
    return google


def _write_identity(base: Path, *, machine_id: UUID, secret: str) -> Path:
    path = base / adapters.FOLDER_NAME / bundle.machine_file_name("desktop")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bundle.make_machine_file(machine="desktop", machine_id=machine_id,
                                              secret=secret))  # fmt: skip
    return path


def _receive_own_bundle() -> None:
    """What catching up leaves in a database restored from before the first bundle."""
    ReceivedBundle.objects.create(machine="desktop", sequence=3, received_at=NOW, applied_at=NOW)


def _page() -> str:
    client = make_owner_client()
    unlock(client)
    return client.get(PAGE).content.decode()


@pytest.mark.parametrize("by", ["a sent bundle", "a received own bundle", "a backup", "a sync"])
def test_a_settled_machine_keeps_its_name_and_its_folder(
    on: Path, settings: Settings, by: str
) -> None:
    if by == "a sent bundle":
        Machine.objects.update(sequence=1)
    elif by == "a received own bundle":
        _receive_own_bundle()
    elif by == "a backup":
        services.backup_now(now=NOW)
    else:
        assert services.sync_now(now=NOW).sent is None  # nothing to send, yet the name is there
    assert not services.can_rename()
    with pytest.raises(services.MachineNameLocked) as locked:
        services.rename_machine("laptop")
    assert locked.value.public_message == LOCKED
    assert services.rename_machine("desktop").name == "desktop"
    assert "Đổi tên" not in _page()

    empty = on.with_name("Empty")
    assert services.folder_choices(extra=empty).folders[0].text == NOT_HERE
    with pytest.raises(services.NotThisMachineFolder):
        services.change_folder(folder=empty, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on
    assert not empty.exists()


def test_a_backup_settles_the_machine_and_a_copy_of_the_folder_is_accepted(
    on: Path, settings: Settings
) -> None:
    services.backup_now(now=NOW)
    copy = on.with_name("Copy")
    copytree(on, copy)
    services.change_folder(folder=copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == copy
    assert len(services.list_backups()) == 1


def test_another_machine_with_this_name_does_not_settle_it(keys: FakeKeys, on: Path) -> None:
    _write_identity(on, machine_id=uuid4(), secret=keys.get() or "")
    make_fiction()
    with pytest.raises(services.SameMachineName):
        services.sync_now(now=NOW)
    assert services.can_rename()
    assert "Đổi tên" in _page()
    assert services.folder_choices(extra=on.with_name("Empty")).folders[0].text != NOT_HERE
    assert services.rename_machine("laptop").name == "laptop"
    assert services.sync_now(now=NOW).sent == 1


@pytest.mark.parametrize("why", ["gone", "unreadable"])
def test_a_folder_that_cannot_answer_allows_a_change_but_no_rename(
    on: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    services.backup_now(now=NOW)
    if why == "gone":
        rmtree(on)
    else:
        make_unreadable(monkeypatch, on / "PV-Sync")
    assert not services.can_rename()
    with pytest.raises(services.SyncFolderFailed):
        services.rename_machine("laptop")
    assert "Đổi tên" not in _page()
    other = on.with_name("Other")
    services.change_folder(folder=other, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == other


def test_a_folder_that_cannot_be_listed_is_never_one_without_our_file(
    on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`PV-Sync` is not there, and the folder above it does not say why."""
    assert services.can_rename()
    make_unreadable(monkeypatch, on)
    monkeypatch.setattr(Path, "is_dir", lambda self: True)  # it is there, only not listed
    assert not (on / "PV-Sync").exists()
    assert not services.can_rename()
    assert "Đổi tên" not in _page()
    with pytest.raises(services.SyncFolderFailed):
        services.rename_machine("laptop")


def test_a_picture_added_after_the_copy_keeps_the_folder(on: Path, settings: Settings) -> None:
    """A backup settled the machine, so the copy has its identity file, not the new picture."""
    services.backup_now(now=NOW)
    copy = on.with_name("Copy")
    copytree(on, copy)
    media.add_media(make_fiction().pk, mode=PrivacyMode.PRIVATE, files=[upload()])
    with pytest.raises(services.PicturesInOldFolder):
        services.change_folder(folder=copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on

    assert services.sync_now(now=NOW).sent == 1  # what the message asks for
    rmtree(copy)
    copytree(on, copy)
    services.change_folder(folder=copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == copy


def test_a_picture_already_in_a_bundle_does_not_keep_the_folder(
    on: Path, settings: Settings
) -> None:
    """Catching up after a restore marks it sent while `sequence` is still 0."""
    services.backup_now(now=NOW)
    media.add_media(make_fiction().pk, mode=PrivacyMode.PRIVATE, files=[upload()])
    (on / adapters.FOLDER_NAME / bundle.bundle_file_name("desktop", 1)).write_bytes(b"bundle-1")
    SyncChange.objects.update(sent_at=NOW, bundle=1)
    copy = on.with_name("Copy")
    copytree(on, copy)
    services.change_folder(folder=copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == copy


def test_naming_reads_the_folder_outside_a_transaction(
    keys: FakeKeys, on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drive can take seconds: SQLite's write lock is not for that."""
    _write_identity(on, machine_id=uuid4(), secret=keys.get() or "")
    outside = len(connection.savepoint_ids)
    depths: list[int] = []
    real = bundle.read_machine_file

    def noted(data: bytes, *, secret: str) -> tuple[str, UUID]:
        depths.append(len(connection.savepoint_ids))
        return real(data, secret=secret)

    monkeypatch.setattr(bundle, "read_machine_file", noted)
    assert services.rename_machine("laptop").name == "laptop"
    assert depths == [outside]


def test_an_identity_no_key_opens_answers_nothing(on: Path) -> None:
    """It may be ours, sealed with a key still on its way: no form, and the text says it."""
    _write_identity(on, machine_id=Machine.objects.get().machine_id, secret=key_at(5))
    assert not services.can_rename()
    with pytest.raises(services.PassphraseChanged):
        services.rename_machine("laptop")


def test_the_identity_is_opened_only_when_its_name_is_there(
    keys: FakeKeys, on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drive can be slow: never on every page view of a machine not settled yet."""
    opened: list[str] = []
    real = bundle.read_machine_file

    def counted(data: bytes, *, secret: str) -> tuple[str, UUID]:
        opened.append("one")
        return real(data, secret=secret)

    monkeypatch.setattr(bundle, "read_machine_file", counted)
    assert "Đổi tên" in _page()
    assert opened == []
    _write_identity(on, machine_id=uuid4(), secret=keys.get() or "")
    assert services.can_rename()
    assert opened == ["one"]
    Machine.objects.update(sequence=1)
    assert not services.can_rename()
    assert opened == ["one"]


def test_a_refused_rename_from_a_stale_tab_shows_no_form(on: Path) -> None:
    client = make_owner_client()
    unlock(client)
    assert "Đổi tên" in client.get(PAGE).content.decode()
    services.backup_now(now=NOW)
    refused = client.post(f"{PAGE}rename/", {"name": "laptop"}).content.decode()
    assert LOCKED in refused
    assert "Đổi tên" not in refused
    assert Machine.objects.get().name == "desktop"
