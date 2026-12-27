"""The folder the app keeps itself, and what stops when it is gone (docs/modules/sync.md →
The folder is kept by the app). A gone folder is the folder error, never "no folder", and
it is never made again."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from shutil import rmtree
from typing import Any

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters as media_adapters
from apps.media import services as media
from apps.media.models import Media
from apps.media.tests.factories import drop_copies, upload
from apps.sync import adapters, selectors, services
from apps.sync.models import Machine, OutgoingBundle, ProblemKind, SyncProblem
from apps.sync.tests.fakes import FakeKeys
from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode
from shared.sync_folder import SYNC_FOLDER_FILENAME, read_sync_folder, write_sync_folder
from tests.helpers import make_owner_client, unlock

NOW = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE
PAGE = "/admin/sync/machine/"
FOLDER_ERROR = "Không đọc hoặc ghi được thư mục đồng bộ."
BACKUP_FOLDER_ERROR = "Không đọc hoặc ghi được thư mục sao lưu trong thư mục đồng bộ."
RESTORE_FOLDER_ERROR = (
    "Không đọc được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi thử lại."
)


@pytest.fixture
def on(keys: FakeKeys, google: Path) -> Path:
    """A machine turned on with the folder it kept."""
    services.turn_on(name="desktop", now=NOW)
    return google


def _remove_folder(folder: Path, data_dir: Path) -> None:
    rmtree(folder)


def _block_the_kept_file(folder: Path, data_dir: Path) -> None:
    kept = data_dir / SYNC_FOLDER_FILENAME
    kept.unlink()
    kept.mkdir()  # reading a directory fails, as a file held by another program does


type Loss = Callable[[Path, Path], None]
losses = pytest.mark.parametrize("lose", [_remove_folder, _block_the_kept_file])


def _files(folder: Path) -> list[Path]:
    return sorted(folder.rglob("*"))


@pytest.mark.django_db
def test_no_folder_chosen_says_where_to_choose_it(keys: FakeKeys, google: Path) -> None:
    services.turn_on(name="desktop", now=NOW)
    (google.parents[2] / "data" / SYNC_FOLDER_FILENAME).unlink()
    with pytest.raises(services.NoSyncFolder) as refused:
        services.sync_now(now=NOW)
    assert refused.value.public_message == ("Chưa chọn thư mục đồng bộ: mở trang Đồng bộ để chọn.")


@pytest.mark.django_db
def test_the_kept_folder_is_read_at_every_use(on: Path, settings: Settings) -> None:
    assert services.base_dir() == on
    moved = on.with_name("Moved")
    on.rename(moved)
    write_sync_folder(Path(settings.DATA_DIR), moved)
    assert services.base_dir() == moved  # no restart


@pytest.mark.django_db
def test_a_fixed_folder_neither_reads_nor_writes_the_kept_file(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    kept = Path(settings.DATA_DIR) / SYNC_FOLDER_FILENAME
    services.turn_on(name="desktop", now=NOW)
    assert not kept.exists()
    write_sync_folder(Path(settings.DATA_DIR), tmp_path / "elsewhere")
    services.turn_on(now=NOW)
    assert services.base_dir() == drive.parent
    assert read_sync_folder(Path(settings.DATA_DIR)) == tmp_path / "elsewhere"


@losses
@pytest.mark.django_db
def test_sync_stops_with_the_folder_error_and_keeps_the_problem(
    on: Path, settings: Settings, lose: Loss, caplog: pytest.LogCaptureFixture
) -> None:
    make_fiction("Truyện CANARY-PRIVATE")
    lose(on, Path(settings.DATA_DIR))
    before = _files(on)
    with caplog.at_level(logging.DEBUG), pytest.raises(services.SyncFolderFailed) as failed:
        services.sync_now(now=NOW)
    assert failed.value.public_message == FOLDER_ERROR
    assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.FOLDER
    assert not OutgoingBundle.objects.exists()
    assert Machine.objects.get().sequence == 0
    assert SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert _files(on) == before
    assert on.exists() == bool(before)
    assert on.name not in caplog.text


@pytest.mark.django_db
def test_a_gone_folder_is_the_folder_error_even_when_the_ring_is_empty_too(
    keys: FakeKeys, on: Path
) -> None:
    keys.stored = None
    rmtree(on)
    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)
    with pytest.raises(services.BackupError, match="thư mục sao lưu"):
        services.backup_now(now=NOW)
    assert not on.exists()


@losses
@pytest.mark.django_db
def test_the_daily_backup_stops_with_the_folder_error(
    on: Path, settings: Settings, lose: Loss
) -> None:
    lose(on, Path(settings.DATA_DIR))
    before = _files(on)
    with pytest.raises(services.BackupError) as failed:
        services.backup_if_due(now=NOW)
    assert str(failed.value) == BACKUP_FOLDER_ERROR
    assert Machine.objects.get().backup_problem == "folder"
    assert _files(on) == before
    with pytest.raises(services.SyncFolderUnreadable):
        services.list_backups()


@pytest.mark.django_db
def test_a_folder_that_goes_while_a_bundle_is_sealed_is_not_made_again(
    on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The push backs up first, for seconds: the folder may go between the two writes."""
    make_fiction()
    real_seal = adapters.seal

    def seal_then_lose(data: bytes, secret: str) -> bytes:
        sealed = real_seal(data, secret)
        if on.exists():
            rmtree(on)
        return sealed

    monkeypatch.setattr(adapters, "seal", seal_then_lose)
    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)
    assert not on.exists()


@losses
@pytest.mark.django_db
def test_a_push_copy_and_a_waiting_bundle_wait_for_the_folder(
    on: Path, settings: Settings, lose: Loss
) -> None:
    assert services.sync_now(now=NOW).sent is None
    OutgoingBundle.objects.create(sequence=1, data=b"waiting", created_at=NOW)
    lose(on, Path(settings.DATA_DIR))
    before = _files(on)
    with pytest.raises(services.SyncFolderFailed):
        services.push(now=NOW)
    assert OutgoingBundle.objects.count() == 1
    assert _files(on) == before


@losses
@pytest.mark.django_db
def test_pictures_stop_with_the_folder_error(on: Path, settings: Settings, lose: Loss) -> None:
    story = make_fiction()
    [picture] = media.add_media(story.pk, mode=PRIVATE, files=[upload()])
    drop_copies()
    lose(on, Path(settings.DATA_DIR))
    before = _files(on)
    with pytest.raises(services.SyncFolderFailed):
        media.read_picture(picture.pk, mode=PRIVATE, small=False)
    assert media.picture_problem(picture) == FOLDER_ERROR
    other = make_fiction("Truyện khác")
    with pytest.raises(services.SyncFolderFailed):
        media.add_media(other.pk, mode=PRIVATE, files=[upload()])
    assert Media.objects.count() == 1
    assert _files(on) == before


@losses
@pytest.mark.django_db
def test_nothing_is_sealed_but_the_ring_still_opens(
    keys: FakeKeys, on: Path, settings: Settings, lose: Loss
) -> None:
    sealed = services.seal_secret(b"thu")
    ring = keys.get()
    lose(on, Path(settings.DATA_DIR))
    before = _files(on)
    loaded = services.load_keys()
    assert loaded is not None
    assert loaded.sealing is None
    with pytest.raises(services.SyncFolderFailed):
        services.seal_secret(b"thu")
    assert services.open_secret(sealed) == b"thu"
    assert keys.get() == ring
    assert _files(on) == before


@losses
@pytest.mark.django_db
def test_applying_received_bundles_stops_with_the_error(
    on: Path, settings: Settings, lose: Loss
) -> None:
    lose(on, Path(settings.DATA_DIR))
    before = _files(on)
    with pytest.raises(services.SyncFolderFailed):
        services.apply_received(now=NOW)
    assert services.check_folder_passphrase("x").status is services.IdentityCheckStatus.UNREADABLE
    assert _files(on) == before


@losses
@pytest.mark.django_db
def test_the_page_still_renders_whole(on: Path, settings: Settings, lose: Loss) -> None:
    lose(on, Path(settings.DATA_DIR))
    client = make_owner_client()
    unlock(client)
    assert client.post(f"{PAGE}sync-now/").status_code == 302
    page = client.get(PAGE).content.decode()
    assert "Chìa khóa: có ở máy này; chưa đọc được thư mục đồng bộ" in page
    for text in ("Đồng bộ ngay", "Sao lưu ngay", "Đổi thư mục", "không đọc hoặc ghi được"):
        assert text in page
    assert "chưa chọn" not in page  # it was chosen: it only cannot be read
    if lose is _block_the_kept_file:
        assert "Thư mục đồng bộ: chưa đọc được" in page
    if lose is _remove_folder:
        assert (
            f"Không thấy thư mục đồng bộ “{on}”. Mở Google Drive rồi tải lại trang; nếu thư "
            "mục đã chuyển chỗ, bấm “Đổi thư mục”; nếu lỡ xóa, lấy lại từ thùng rác của "
            "Google Drive." in page
        )
    else:
        assert FOLDER_ERROR in page
    assert selectors.machine_status(mode=PRIVATE).folder_state is selectors.FolderState.GONE


@pytest.mark.django_db
@pytest.mark.parametrize(
    "place",
    ["the vault", "beside the vault's notes", "the data dir", "outside the stand-in drive"],
)
def test_a_kept_folder_now_in_a_forbidden_place_is_not_used(
    on: Path, settings: Settings, tmp_path: Path, place: str
) -> None:
    """The vault moved, or `sync-folder.txt` was edited, while the app runs; or a try run finds
    a real folder kept."""
    make_fiction()
    if place == "the vault":
        settings.IDEAVERSE_DIR = on
    elif place == "beside the vault's notes":
        settings.IDEAVERSE_DIR = on.parent
    elif place == "outside the stand-in drive":
        settings.STAND_IN_DRIVE = tmp_path / "stand-in"
    else:
        write_sync_folder(Path(settings.DATA_DIR), Path(settings.DATA_DIR) / "Drive")
        (Path(settings.DATA_DIR) / "Drive").mkdir()
    before = _files(tmp_path)
    with pytest.raises(services.SyncFolderFailed):
        services.base_dir()
    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)
    with pytest.raises(services.BackupError, match="thư mục sao lưu"):
        services.backup_now(now=NOW)
    with pytest.raises(services.SyncFolderFailed):
        media.add_media(make_fiction().pk, mode=PRIVATE, files=[upload()])
    services.load_keys()  # repairs no key file there
    assert _files(tmp_path) == before

    client = make_owner_client()
    unlock(client)
    page = client.get(PAGE).content.decode()
    assert FOLDER_ERROR in page
    assert "Không thấy thư mục đồng bộ" not in page
    assert "Đổi thư mục" in page


@pytest.mark.django_db
def test_a_folder_that_goes_right_after_the_check_is_not_made_again(
    on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = adapters.sync_folder()
    assert folder is not None
    pictures = media_adapters.media_folder()
    real_check = adapters.require_kept_base

    def check_then_lose(base: Path) -> None:
        real_check(base)
        rmtree(base)

    writes: tuple[Callable[[], object], ...] = (
        lambda: folder.write_new("desktop-000001.age", b"sealed"),
        lambda: pictures.write_new("2026-12/a.age", b"sealed"),
    )
    for write in writes:
        with monkeypatch.context() as patch:
            patch.setattr(adapters, "require_kept_base", check_then_lose)
            with pytest.raises(FileNotFoundError):
                write()
        assert not on.exists()
        on.mkdir()


@pytest.mark.django_db
def test_an_unreadable_folder_without_a_local_key_is_not_called_not_turned_on(
    keys: FakeKeys, on: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.backup_now(now=NOW)
    sealed = services.seal_secret(b"thu")
    name = services.list_backups()[0].name
    adapters.database_copy.copy_to(Path(settings.DATA_DIR) / "vault.sqlite3")
    keys.stored = None
    real_iterdir = Path.iterdir

    def unlisted(self: Path) -> Iterator[Path]:
        if self == on:
            raise PermissionError("Drive could not list this")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", unlisted)
    for use in (
        lambda: services.sync_now(now=NOW),
        lambda: services.push(now=NOW),
        lambda: services.seal_secret(b"thu"),
        lambda: services.open_secret(sealed),
    ):
        with pytest.raises(services.SyncFolderFailed):
            use()
    with pytest.raises(services.BackupError) as failed:
        services.backup_now(now=NOW)
    assert str(failed.value) == BACKUP_FOLDER_ERROR
    with pytest.raises(services.BackupError) as failed:
        services.restore_backup(name, now=NOW)
    assert str(failed.value) == RESTORE_FOLDER_ERROR


def _block_key_files(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Drive lists the files but cannot download them: only reading them fails."""
    real_read = Path.read_text

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name.startswith("PV-Chia-khoa") and (not names or self.name in names):
            raise OSError(362, "The cloud file provider is not running", str(self))
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


@pytest.mark.django_db
def test_a_key_file_not_downloaded_yet_is_the_folder_error_when_no_key_is_known(
    keys: FakeKeys, on: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = services.backup_now(now=NOW)
    adapters.database_copy.copy_to(Path(settings.DATA_DIR) / "vault.sqlite3")
    ring = keys.get()
    keys.stored = None
    before = _files(on)
    with monkeypatch.context() as patch:
        _block_key_files(patch)
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=NOW)
        with pytest.raises(services.SyncFolderFailed):
            services.seal_secret(b"thu")
        for back_up in (services.backup_now, partial(services.restore_backup, name)):
            with pytest.raises(services.BackupError) as failed:
                back_up(now=NOW)
            assert str(failed.value) == BACKUP_FOLDER_ERROR
        assert _files(on) == before
    services.sync_now(now=NOW)  # downloaded: the key comes back by itself
    assert keys.get() == ring


@pytest.mark.django_db
def test_one_key_file_that_cannot_be_read_never_stops_a_machine_that_knows_a_key(
    keys: FakeKeys, on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [good] = on.glob("PV-Chia-khoa*.txt")
    (on / "PV-Chia-khoa-20261222-ZZZZZZZZ.txt").write_text("x", encoding="utf-8")
    _block_key_files(monkeypatch, "PV-Chia-khoa-20261222-ZZZZZZZZ.txt")
    keys.stored = None
    make_fiction()
    assert services.sync_now(now=NOW).sent == 1
    assert good.exists()


@pytest.mark.django_db
def test_turning_on_beside_a_key_file_not_downloaded_makes_no_second_key(
    keys: FakeKeys, on: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Machine.objects.all().delete()
    keys.stored = None
    before = _files(on)
    _block_key_files(monkeypatch)
    with pytest.raises(services.KeyNotFoundYet):
        services.turn_on(folder=on, name="laptop", now=NOW + timedelta(minutes=5))
    assert _files(on) == before
    assert keys.get() is None
    assert not Machine.objects.exists()


@losses
@pytest.mark.django_db
def test_a_failing_key_store_does_not_carry_the_path_into_the_log(
    keys: FakeKeys,
    on: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    lose: Loss,
) -> None:
    def refuse() -> str | None:
        raise adapters.KeyStoreError

    lose(on, Path(settings.DATA_DIR))
    monkeypatch.setattr(keys, "get", refuse)
    status = selectors.machine_status(mode=PRIVATE)
    assert status.folder_state is selectors.FolderState.GONE
    assert status.key_text == services.KeyStoreUnreadable.public_message
    assert "PersonalVault" not in caplog.text


@pytest.mark.django_db
def test_restoring_with_the_folder_gone_is_the_folder_error(
    keys: FakeKeys, on: Path, settings: Settings
) -> None:
    name = services.backup_now(now=NOW)
    adapters.database_copy.copy_to(Path(settings.DATA_DIR) / "vault.sqlite3")
    keys.stored = None
    rmtree(on)
    with pytest.raises(services.BackupError) as failed:
        services.restore_backup(name, now=NOW)
    assert str(failed.value) == RESTORE_FOLDER_ERROR


@pytest.mark.django_db(transaction=True)
def test_a_restored_database_keeps_this_computers_folder(on: Path, settings: Settings) -> None:
    data_dir = Path(settings.DATA_DIR)
    name = services.backup_now(now=NOW)
    adapters.database_copy.copy_to(data_dir / "vault.sqlite3")
    moved = on.with_name("Moved")
    on.rename(moved)
    write_sync_folder(data_dir, moved)
    try:
        assert services.restore_backup(name, now=NOW + timedelta(minutes=1))
    finally:
        connection.close()
    assert read_sync_folder(data_dir) == moved
