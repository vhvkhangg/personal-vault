"""Refusing to switch to a folder copied before the last picture or sync
(docs/modules/sync.md → Turning on from the page (S5b) → Changing the folder)."""

from __future__ import annotations

import html
from datetime import UTC, datetime
from pathlib import Path
from shutil import copytree, move, rmtree
from uuid import uuid4

import pytest
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import services as media
from apps.media.tests.factories import upload
from apps.sync import adapters, bundle, services
from apps.sync.models import Machine, OutgoingBundle
from apps.sync.tests.fakes import FakeKeys, files_under, make_unreadable
from shared.privacy import PrivacyMode
from shared.sync_folder import read_sync_folder
from tests.helpers import make_owner_client, unlock

NOW = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE
FOLDER_PAGE = "/admin/sync/machine/folder/"

pytestmark = pytest.mark.django_db


@pytest.fixture
def on(keys: FakeKeys, google: Path) -> Path:
    services.turn_on(folder=google, name="desktop", now=NOW)
    return google


@pytest.mark.parametrize("synced_first", [False, True])
def test_picture_added_after_copy_is_refused_regardless_of_sequence(
    on: Path, settings: Settings, synced_first: bool
) -> None:
    if synced_first:
        make_fiction("Truyện trước ảnh")
        assert services.sync_now(now=NOW).sent == 1
        assert Machine.objects.get().sequence == 1
    else:
        services.backup_now(now=NOW)
        assert Machine.objects.get().sequence == 0

    copy = on.with_name("Copy")
    copytree(on, copy)
    media.add_media(make_fiction("Truyện có ảnh").pk, mode=PRIVATE, files=[upload()])
    before_copy = files_under(copy)

    with pytest.raises(services.PicturesInOldFolder) as refused:
        services.change_folder(folder=copy, now=NOW)
    assert refused.value.public_message == (
        "Ảnh của máy này đang nằm trong thư mục hiện tại. Bấm “Đồng bộ ngay” trước, rồi chép "
        "cả thư mục sang chỗ mới và chọn lại."
    )
    assert read_sync_folder(Path(settings.DATA_DIR)) == on
    assert files_under(copy) == before_copy


def test_picture_in_failed_outgoing_bundle_is_refused_then_passes_after_delivery_and_recopy(
    on: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_fiction("Truyện trước")
    assert services.sync_now(now=NOW).sent == 1
    copy = on.with_name("Copy")
    copytree(on, copy)

    media.add_media(make_fiction("Truyện có ảnh chờ gửi").pk, mode=PRIVATE, files=[upload()])
    real_write = adapters.SyncFolder.write_new

    def fail_bundle_two(self: adapters.SyncFolder, name: str, data: bytes) -> None:
        if name == bundle.bundle_file_name("desktop", 2):
            raise OSError("Drive stalled")
        real_write(self, name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters.SyncFolder, "write_new", fail_bundle_two)
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=NOW)

    assert OutgoingBundle.objects.filter(sequence=2).exists()
    with pytest.raises(services.PicturesInOldFolder):
        services.change_folder(folder=copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on

    # Delivering bundle 2 leaves `copy` stale; making a fresh copy passes.
    assert services.sync_now(now=NOW).sent == 2
    assert not OutgoingBundle.objects.exists()
    with pytest.raises(services.StaleFolderCopy) as stale:
        services.change_folder(folder=copy, now=NOW)
    assert stale.value.public_message == (
        "Bản chép này cũ hơn thư mục đang dùng: thiếu lần đồng bộ mới nhất của máy này. "
        "Chép lại cả thư mục sang chỗ mới rồi chọn lại."
    )
    assert read_sync_folder(Path(settings.DATA_DIR)) == on

    fresh_copy = on.with_name("FreshCopy")
    copytree(on, fresh_copy)
    services.change_folder(folder=fresh_copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == fresh_copy


def test_own_bundles_above_restored_sequence_still_refuse_stale_copy(
    on: Path, settings: Settings
) -> None:
    make_fiction("Gói 1")
    assert services.sync_now(now=NOW).sent == 1
    stale_copy = on.with_name("StaleCopy")
    copytree(on, stale_copy)

    make_fiction("Gói 2")
    assert services.sync_now(now=NOW).sent == 2
    make_fiction("Gói 3")
    assert services.sync_now(now=NOW).sent == 3

    # Simulate a restored machine whose Machine.sequence is 1 while the folder has bundles up to 3.
    Machine.objects.update(sequence=1)
    with pytest.raises(services.StaleFolderCopy):
        services.change_folder(folder=stale_copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on

    up_to_date = on.with_name("UpToDate")
    copytree(on, up_to_date)
    services.change_folder(folder=up_to_date, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == up_to_date


@pytest.mark.parametrize("why", ["gone", "unreadable", "pv_sync_unreadable"])
def test_gone_or_unreadable_old_folder_allows_switching_as_today(
    on: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    make_fiction("Gói 1")
    assert services.sync_now(now=NOW).sent == 1
    stale_copy = on.with_name("StaleCopy")
    copytree(on, stale_copy)

    make_fiction("Gói 2")
    assert services.sync_now(now=NOW).sent == 2

    with monkeypatch.context() as patch:
        if why == "gone":
            rmtree(on)
        elif why == "unreadable":
            make_unreadable(patch, on)
        else:
            make_unreadable(patch, on / adapters.FOLDER_NAME)
        services.change_folder(folder=stale_copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == stale_copy


def test_another_machines_folder_keeps_not_this_machine_folder_message(
    keys: FakeKeys, on: Path, settings: Settings
) -> None:
    make_fiction("Gói 1")
    assert services.sync_now(now=NOW).sent == 1
    other = on.with_name("Other")
    (other / adapters.FOLDER_NAME).mkdir(parents=True)
    ring = keys.get() or ""
    adapters.write_key_file(other, ring)
    (other / adapters.FOLDER_NAME / bundle.machine_file_name("laptop")).write_bytes(
        bundle.make_machine_file(machine="laptop", machine_id=uuid4(), secret=ring)
    )

    with pytest.raises(services.NotThisMachineFolder):
        services.change_folder(folder=other, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on


def test_folder_page_shows_stale_copy_and_picture_refusals_without_saving(
    on: Path, settings: Settings
) -> None:
    make_fiction("Gói 1")
    assert services.sync_now(now=NOW).sent == 1
    copy = on.with_name("Copy")
    copytree(on, copy)
    make_fiction("Gói 2")
    assert services.sync_now(now=NOW).sent == 2

    client = make_owner_client()
    unlock(client)
    stale_response = client.post(FOLDER_PAGE, {"folder": str(copy)})
    assert stale_response.status_code == 200
    assert services.StaleFolderCopy.public_message in html.unescape(stale_response.content.decode())
    assert read_sync_folder(Path(settings.DATA_DIR)) == on

    media.add_media(make_fiction("Ảnh mới").pk, mode=PRIVATE, files=[upload()])
    pic_response = client.post(FOLDER_PAGE, {"folder": str(copy)})
    assert pic_response.status_code == 200
    assert services.PicturesInOldFolder.public_message in html.unescape(
        pic_response.content.decode()
    )
    assert read_sync_folder(Path(settings.DATA_DIR)) == on


def test_unsettled_machine_with_foreign_bundles_under_its_name_may_move_to_empty_folder(
    keys: FakeKeys, on: Path, settings: Settings
) -> None:
    """Turned on as `desktop` before Drive brought the real desktop's bundles: moving to an
    empty folder must not treat those foreign bundles as this machine's own."""
    ring = keys.get() or ""
    pv_sync = on / adapters.FOLDER_NAME
    pv_sync.mkdir(parents=True, exist_ok=True)
    (pv_sync / bundle.bundle_file_name("desktop", 3)).write_bytes(
        bundle.make_bundle([], machine="desktop", sequence=3, now=NOW, secret=ring)
    )
    with pytest.raises(services.SameMachineName):
        services.sync_now(now=NOW)

    empty = on.with_name("Empty")
    services.change_folder(folder=empty, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == empty


def test_picture_in_vanished_bundle_refuses_move_as_pictures_in_old_folder(
    on: Path, settings: Settings
) -> None:
    """Copy after bundle 1, add picture, push 2, then bundle 2 vanishes from the folder in use:
    both folders end at 1, yet the picture's data is not in the copy."""
    make_fiction("Gói 1")
    assert services.sync_now(now=NOW).sent == 1
    copy = on.with_name("Copy")
    copytree(on, copy)

    media.add_media(make_fiction("Truyện có ảnh gói 2").pk, mode=PRIVATE, files=[upload()])
    assert services.sync_now(now=NOW).sent == 2
    (on / adapters.FOLDER_NAME / bundle.bundle_file_name("desktop", 2)).unlink()

    with pytest.raises(services.PicturesInOldFolder):
        services.change_folder(folder=copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on

    # After resyncing (bundle 3 carries the picture again) and making a new copy, the move passes.
    assert services.sync_now(now=NOW).sent == 3
    fresh_copy = on.with_name("FreshCopy")
    copytree(on, fresh_copy)
    services.change_folder(folder=fresh_copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == fresh_copy


def test_folder_page_picture_refusal_hides_nsfw_story_without_pin(
    on: Path, settings: Settings
) -> None:
    make_fiction("Gói 1")
    assert services.sync_now(now=NOW).sent == 1
    copy = on.with_name("Copy")
    copytree(on, copy)
    nsfw_story = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)
    [picture] = media.add_media(nsfw_story.pk, mode=PRIVATE, files=[upload()])

    public_client = make_owner_client()  # without the PIN
    response = public_client.post(FOLDER_PAGE, {"folder": str(copy)})
    assert response.status_code == 200
    page = html.unescape(response.content.decode())
    assert services.PicturesInOldFolder.public_message in page
    assert "CANARY-PRIVATE" not in page
    assert str(nsfw_story.pk) not in page
    assert str(picture.pk) not in page
    assert read_sync_folder(Path(settings.DATA_DIR)) == on


def test_moving_all_sync_subfolders_with_a_sent_picture_passes(
    on: Path, settings: Settings
) -> None:
    """The owner moves PV-Sync, PV-Backup, PV-Media and the key file out of the old folder
    while the empty parent folder stays: switching to the new folder must pass."""
    media.add_media(make_fiction("Truyện có ảnh đã gửi").pk, mode=PRIVATE, files=[upload()])
    assert services.sync_now(now=NOW).sent == 1
    services.backup_now(now=NOW)

    moved = on.with_name("Moved")
    moved.mkdir()
    for entry in list(on.iterdir()):
        move(str(entry), str(moved / entry.name))
    assert on.is_dir()
    assert not (on / adapters.FOLDER_NAME).exists()

    services.change_folder(folder=moved, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == moved
    assert not (on / adapters.FOLDER_NAME).exists()


def test_sequence_zero_picture_without_pv_sync_still_refuses_move(
    on: Path, settings: Settings
) -> None:
    """Before any bundle is sent, PV-Sync may not exist yet, and an unsent picture still
    refuses the move."""
    assert Machine.objects.get().sequence == 0
    assert not (on / adapters.FOLDER_NAME).exists()
    media.add_media(make_fiction("Ảnh chưa đồng bộ").pk, mode=PRIVATE, files=[upload()])

    other = on.with_name("Other")
    with pytest.raises(services.PicturesInOldFolder):
        services.change_folder(folder=other, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on


def test_emptied_existing_pv_sync_with_sent_picture_still_refuses_move(
    on: Path, settings: Settings
) -> None:
    """An existing but emptied PV-Sync still counts its sent picture as not delivered."""
    media.add_media(make_fiction("Truyện có ảnh").pk, mode=PRIVATE, files=[upload()])
    assert services.sync_now(now=NOW).sent == 1
    copy = on.with_name("Copy")
    copytree(on, copy)
    for path in (on / adapters.FOLDER_NAME).iterdir():
        path.unlink()
    assert (on / adapters.FOLDER_NAME).is_dir()

    with pytest.raises(services.PicturesInOldFolder):
        services.change_folder(folder=copy, now=NOW)
    assert read_sync_folder(Path(settings.DATA_DIR)) == on
