"""The pictures each machine keeps for itself (docs/modules/media.md → S6b): kept on upload, on
opening and in the background, and opened with the sync folder gone."""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, selectors, services
from apps.media.models import Media
from apps.media.tests.factories import (
    T0,
    TEST_KEY,
    drop_copies,
    picture_bytes,
    private_picture,
    upload,
)
from apps.sync import adapters as sync_adapters
from apps.sync import services as sync
from apps.sync.keys import identity_of
from apps.sync.models import Machine
from apps.sync.services.lock import changing_folder
from apps.sync.tests.fakes import key_at
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from shared.sync_folder import write_sync_folder

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
GB, MB = 1024**3, 1024**2
ENOUGH = 5 * GB + 31 * MB
SIZES = pytest.mark.parametrize("small", [True, False])
pytestmark = pytest.mark.django_db


@pytest.fixture
def here(drive: Path, settings: Any) -> Path:
    """Where this machine keeps its pictures."""
    return Path(settings.DATA_DIR) / "media"


def _add(*, color: str = "red", now: datetime = T0) -> Media:
    [row] = services.add_media(
        make_fiction(f"Synthetic {color} picture").pk,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color=color))],
        now=now,
    )
    return row


def _path(row: Media, *, small: bool) -> str:
    return services.small_path(row) if small else services.original_path(row)


def _paths(*rows: Media) -> set[str]:
    """Both files of each image."""
    return {_path(row, small=small) for row in rows for small in (True, False)}


def _files(root: Path) -> dict[str, bytes]:
    """Every file below `root`; none when there is no such folder."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _opens(row: Media, *, color: str = "red", mode: PrivacyMode = PRIVATE) -> bool:
    small = services.read_picture(row.pk, mode=mode, small=True)
    original = services.read_picture(row.pk, mode=mode, small=False)
    return (
        original.data == picture_bytes(color=color)
        and small.data == adapters.small_picture(original.data)
        and small.content_type == "image/webp"
    )


class Watched(adapters.MediaFolder):
    """The sync folder, noting each file read and doing something before each picture."""

    def __init__(self, path: Path, *, before: Callable[[str], None] = lambda rel: None) -> None:
        super().__init__(path)
        self.pictures: list[str] = []
        self._before = before

    def read(self, rel: str) -> bytes:
        self.pictures.append(rel)
        self._before(rel)
        return super().read(rel)


def _watch(
    monkeypatch: pytest.MonkeyPatch, drive: Path, *, before: Callable[[str], None] | None = None
) -> Watched:
    folder = Watched(drive) if before is None else Watched(drive, before=before)
    monkeypatch.setattr(adapters, "media_folder", lambda: folder)
    return folder


class Untouchable(adapters.MediaFolder):
    """A sync folder nobody may use."""

    def __getattribute__(self, name: str) -> Any:
        raise AssertionError(f"the sync folder was used ({name})")


def _forbidden(*args: object) -> None:
    raise AssertionError("the sync folder was used")


def _forbid_folder(monkeypatch: pytest.MonkeyPatch, drive: Path) -> None:
    monkeypatch.setattr(adapters, "media_folder", lambda: Untouchable(drive))


def _set_free(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    monkeypatch.setattr(adapters, "free_bytes", lambda path: free)


def _lose_folder(settings: Any) -> None:
    """The app chose the folder itself and it is gone now."""
    settings.SYNC_DIR = None
    write_sync_folder(Path(settings.DATA_DIR), Path(settings.DATA_DIR).parent / "gone")


def _full_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: Path, data: bytes) -> None:
        raise OSError(f"synthetic full disk at {path}")

    monkeypatch.setattr(adapters, "replace_file", refuse)


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What `media` and `sync` logged; saving an entry logs its own search index line."""
    return [r.getMessage() for r in caplog.records if r.name.startswith(("media", "sync"))]


# --- on upload ----------------------------------------------------------------------------------


def test_an_upload_keeps_both_files_byte_for_byte_and_nothing_plain(
    drive: Path, here: Path, tmp_path: Path
) -> None:
    [row] = services.add_media(
        make_fiction("Synthetic CANARY-PRIVATE entry", nsfw=True).pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
        now=T0,
    )
    assert _files(here).keys() == _paths(row)
    assert _files(here) == _files(drive)
    small = adapters.small_picture(private_picture())
    for data in _files(tmp_path).values():
        assert b"CANARY-PRIVATE" not in data
        assert small not in data


def test_an_upload_whose_copy_fails_is_added_all_the_same(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _full_disk(monkeypatch)
    row = _add()
    assert Media.objects.get() == row
    assert _files(here) == {}
    assert _opens(row)
    assert str(row.pk) in caplog.text
    assert "OSError" in caplog.text
    assert "full disk" not in caplog.text


@pytest.mark.parametrize(("free", "is_kept"), [(ENOUGH - 1, False), (ENOUGH, True)])
def test_an_upload_keeps_a_copy_only_with_room(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, free: int, is_kept: bool
) -> None:
    _set_free(monkeypatch, free)
    row = _add()
    assert _files(here).keys() == (_paths(row) if is_kept else set())
    assert _opens(row)
    assert _files(here).keys() == (_paths(row) if is_kept else set())


@pytest.mark.parametrize(("free", "is_kept"), [(ENOUGH - 1, False), (ENOUGH, True)])
def test_the_room_is_checked_with_the_write_one_writer_at_a_time(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, free: int, is_kept: bool
) -> None:
    alone: list[bool] = []

    def free_bytes(path: Path) -> int:
        alone.append(adapters._keeping.locked())
        return free

    monkeypatch.setattr(adapters, "free_bytes", free_bytes)
    adapters.local_pictures().keep("2026-12/a.age", b"sealed")
    assert _files(here) == ({"2026-12/a.age": b"sealed"} if is_kept else {})
    assert alone == [True]


def test_the_room_is_that_of_the_data_dir(
    drive: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Path] = []

    def free(path: Path) -> int:
        asked.append(path)
        return ENOUGH

    monkeypatch.setattr(adapters, "free_bytes", free)
    assert adapters.local_pictures().has_room()
    assert asked == [Path(settings.DATA_DIR)]


def test_an_upload_that_drive_refuses_adds_nothing_and_keeps_nothing(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Full(adapters.MediaFolder):
        def write_new(self, rel: str, data: bytes) -> None:
            raise OSError("synthetic full disk")

    monkeypatch.setattr(adapters, "media_folder", lambda: Full(drive))
    with pytest.raises(sync.SyncFolderFailed):
        _add()
    assert not Media.objects.exists()
    assert _files(here) == {}


# --- on opening ---------------------------------------------------------------------------------


@SIZES
@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_a_picture_not_here_is_read_from_drive_and_kept(
    drive: Path, here: Path, small: bool, mode: PrivacyMode
) -> None:
    row = _add()
    drop_copies()
    shown = services.read_picture(row.pk, mode=mode, small=small)
    expected = picture_bytes()
    assert shown.data == (adapters.small_picture(expected) if small else expected)
    rel = _path(row, small=small)
    assert _files(here) == {rel: (drive / rel).read_bytes()}


@SIZES
def test_a_picture_that_cannot_be_kept_is_shown_all_the_same(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, small: bool
) -> None:
    row = _add()
    drop_copies()
    _full_disk(monkeypatch)
    assert services.read_picture(row.pk, mode=PRIVATE, small=small).data
    assert _files(here) == {}


@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
@pytest.mark.parametrize("folder", ["none chosen", "gone", "untouchable"])
def test_a_kept_picture_opens_without_the_sync_folder(
    drive: Path, settings: Any, monkeypatch: pytest.MonkeyPatch, folder: str, mode: PrivacyMode
) -> None:
    row = _add()
    if folder == "none chosen":
        settings.SYNC_DIR = None
    elif folder == "gone":
        _lose_folder(settings)
    else:
        _forbid_folder(monkeypatch, drive)
        # Nor the key files in it: the ring of this machine opens the picture.
        monkeypatch.setattr(sync_adapters, "sync_base_dir", _forbidden)
        monkeypatch.setattr(sync_adapters, "read_key_files", _forbidden)
    assert _opens(row, mode=mode)
    assert services.picture_problem(row) is None


def test_a_kept_picture_still_needs_sync_turned_on(drive: Path) -> None:
    row = _add()
    Machine.objects.all().delete()
    with pytest.raises(sync.NotSetUp):
        services.read_picture(row.pk, mode=PRIVATE, small=True)
    assert services.picture_problem(row) == sync.NotSetUp.public_message


@SIZES
def test_a_picture_not_here_with_no_folder_answers_the_folder_error(
    drive: Path, settings: Any, small: bool
) -> None:
    row = _add()
    drop_copies()
    settings.SYNC_DIR = None
    with pytest.raises(sync.NoSyncFolder):
        services.read_picture(row.pk, mode=PRIVATE, small=small)
    _lose_folder(settings)
    with pytest.raises(sync.SyncFolderFailed):
        services.read_picture(row.pk, mode=PRIVATE, small=small)


def test_a_hidden_picture_stays_hidden_with_a_copy_here(drive: Path, here: Path) -> None:
    [row] = services.add_media(
        make_fiction("Synthetic CANARY-PRIVATE entry", nsfw=True).pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
        now=T0,
    )
    assert _files(here).keys() == _paths(row)
    for media_id in (row.pk, uuid4()):
        with pytest.raises(errors.MediaNotFound):
            services.read_picture(media_id, mode=PUBLIC, small=False)


# --- a damaged copy here --------------------------------------------------------------------------


@pytest.fixture(params=["damaged", "another image"])
def bad_copy(request: pytest.FixtureRequest, drive: Path, here: Path) -> tuple[Media, bytes]:
    """An image whose original is wrong here and good on Drive, and the wrong bytes."""
    row, other = _add(), _add(color="blue")
    wrong = b"synthetic damage"
    if request.param == "another image":
        wrong = (here / services.original_path(other)).read_bytes()
    (here / services.original_path(row)).write_bytes(wrong)
    return row, wrong


def test_a_bad_copy_is_replaced_by_the_one_from_drive(
    drive: Path, here: Path, bad_copy: tuple[Media, bytes]
) -> None:
    row, _ = bad_copy
    assert _opens(row)
    assert _files(here) == _files(drive)


def test_a_damaged_small_copy_is_replaced_by_the_one_from_drive(drive: Path, here: Path) -> None:
    row = _add()
    (here / services.small_path(row)).write_bytes(b"synthetic damage")
    assert _opens(row)
    assert _files(here) == _files(drive)


@pytest.mark.parametrize(
    ("on_drive", "error"),
    [("damaged", errors.MediaCannotOpen), ("gone", errors.MediaFileMissing)],
)
def test_a_bad_copy_with_none_on_drive_answers_drives_error_and_stays(
    drive: Path,
    here: Path,
    bad_copy: tuple[Media, bytes],
    on_drive: str,
    error: type[Exception],
) -> None:
    row, wrong = bad_copy
    rel = services.original_path(row)
    if on_drive == "gone":
        (drive / rel).unlink()
    else:
        (drive / rel).write_bytes(b"synthetic damage on Drive")
    with pytest.raises(error):
        services.read_picture(row.pk, mode=PRIVATE, small=False)
    assert (here / rel).read_bytes() == wrong


def test_an_unreadable_copy_here_is_read_from_drive(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _add()

    def refuse(self: adapters.LocalPictures, rel: str) -> bytes:
        raise PermissionError(f"synthetic lock on {rel}")

    monkeypatch.setattr(adapters.LocalPictures, "read", refuse)
    assert _opens(row)


# --- in the background ----------------------------------------------------------------------------


def _three() -> tuple[Media, Media, Media]:
    """Oldest first; the two newest share their time, so the id decides. Nothing is kept."""
    oldest = _add(now=T0 - timedelta(days=40))
    first, second = _add(color="blue"), _add(color="green")
    drop_copies()
    return oldest, first, second


def test_a_run_keeps_every_missing_file_newest_first_and_small_first(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    oldest, first, second = _three()
    folder = _watch(monkeypatch, drive)
    services.keep_pictures()
    assert folder.pictures == [
        _path(row, small=small) for row in (second, first, oldest) for small in (True, False)
    ]
    assert _files(here) == _files(drive)


def test_a_run_reads_only_what_is_missing(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, _ = _add(), _add(color="blue")
    (here / services.original_path(row)).unlink()
    folder = _watch(monkeypatch, drive)
    services.keep_pictures()
    assert folder.pictures == [services.original_path(row)]
    _forbid_folder(monkeypatch, drive)
    services.keep_pictures()
    assert _files(here) == _files(drive)


def test_a_run_starts_no_file_after_five_minutes_and_the_next_one_goes_on(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _three()
    now = [1000.0]

    def slow(rel: str) -> None:
        now[0] += 150

    monkeypatch.setattr(adapters, "monotonic", lambda: now[0])
    folder = _watch(monkeypatch, drive, before=slow)
    for run in (1, 2, 3):
        services.keep_pictures()
        assert len(folder.pictures) == len(_files(here)) == 2 * run
    assert _files(here) == _files(drive)


@pytest.mark.parametrize(("free", "is_kept"), [(ENOUGH - 1, False), (ENOUGH, True)])
def test_a_run_reads_nothing_without_room(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, free: int, is_kept: bool
) -> None:
    row = _add()
    drop_copies()
    _set_free(monkeypatch, free)
    folder = _watch(monkeypatch, drive)
    services.keep_pictures()
    assert set(folder.pictures) == _files(here).keys() == (_paths(row) if is_kept else set())


def test_a_run_stops_when_the_disk_fills_up(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _three()
    room = [ENOUGH + 1]
    monkeypatch.setattr(adapters, "free_bytes", lambda path: room[0])
    folder = _watch(monkeypatch, drive)
    real = adapters.LocalPictures.keep

    def filling(self: adapters.LocalPictures, rel: str, data: bytes) -> None:
        real(self, rel, data)
        room[0] -= 2

    monkeypatch.setattr(adapters.LocalPictures, "keep", filling)
    services.keep_pictures()
    assert len(folder.pictures) == len(_files(here)) == 1


@pytest.mark.parametrize("fails", ["missing", "unreadable", "damaged", "another image"])
def test_a_file_that_fails_is_skipped_and_tried_again(
    drive: Path,
    here: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fails: str,
) -> None:
    older, newer = _add(color="blue"), _add()
    drop_copies()
    rel = services.original_path(newer)
    good = (drive / rel).read_bytes()
    if fails == "missing":
        (drive / rel).unlink()
    elif fails == "damaged":
        (drive / rel).write_bytes(b"synthetic damage")
    elif fails == "another image":
        (drive / rel).write_bytes((drive / services.original_path(older)).read_bytes())
    failing = [fails == "unreadable"]

    def lock(read: str) -> None:
        if failing[0] and read == rel:
            raise PermissionError(f"synthetic lock on {drive / read}")

    folder = _watch(monkeypatch, drive, before=lock)
    with caplog.at_level(logging.DEBUG, logger="media"):
        services.keep_pictures()
        services.keep_pictures()

    assert _files(here).keys() == _paths(older, newer) - {rel}
    assert folder.pictures.count(rel) == 2
    if fails == "missing":
        assert _logged(caplog) == []
    else:
        assert str(newer.pk) in caplog.text
        name = "PermissionError" if fails == "unreadable" else "MediaCannotOpen"
        assert name in caplog.text
    for secret in ("PV-Media", "2026-12", ".age", str(drive), identity_of(TEST_KEY)):
        assert secret not in caplog.text

    failing[0] = False
    (drive / rel).write_bytes(good)
    services.keep_pictures()
    assert _files(here) == _files(drive)


def test_a_file_that_cannot_be_saved_here_does_not_stop_the_run(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _three()
    real = adapters.LocalPictures.keep
    refused: list[str] = []

    def refuse_first(self: adapters.LocalPictures, rel: str, data: bytes) -> None:
        if not refused:
            refused.append(rel)
            raise PermissionError("synthetic lock")
        real(self, rel, data)

    monkeypatch.setattr(adapters.LocalPictures, "keep", refuse_first)
    services.keep_pictures()
    assert _files(here).keys() == _files(drive).keys() - set(refused)


def test_a_run_keeps_the_pictures_whose_key_is_here_and_the_others_once_theirs_is(
    drive: Path, here: Path
) -> None:
    other_key = key_at(5)
    _add()
    [key_file] = drive.parent.glob("PV-Chia-khoa*.txt")
    key_file.unlink()
    sync_adapters.keys.set(other_key)
    own = _add(color="blue")
    drop_copies()

    services.keep_pictures()
    assert _files(here).keys() == _paths(own)

    sync_adapters.write_key_file(drive.parent, TEST_KEY)
    services.keep_pictures()
    assert _files(here) == _files(drive)


def test_a_run_goes_on_when_the_keys_cannot_be_read(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    row = _add()
    drop_copies()

    def fail(data: bytes) -> bytes:
        raise sync.SyncFolderFailed

    monkeypatch.setattr(sync, "open_secret", fail)
    folder = _watch(monkeypatch, drive)
    services.keep_pictures()
    assert set(folder.pictures) == _paths(row)
    assert _files(here) == {}
    assert str(row.pk) in caplog.text
    assert "SyncFolderFailed" in caplog.text


def test_the_image_of_a_trashed_entry_is_kept(drive: Path, here: Path) -> None:
    row = _add()
    vault.trash_entry(row.entry_id, mode=PRIVATE, now=T0)
    drop_copies()
    services.keep_pictures()
    assert _files(here).keys() == _paths(row)


@pytest.mark.parametrize("why", ["not turned on", "none chosen", "gone"])
def test_a_run_without_sync_or_folder_returns_quietly(
    drive: Path,
    here: Path,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    why: str,
) -> None:
    _add()
    drop_copies()
    if why == "not turned on":
        Machine.objects.all().delete()
        _forbid_folder(monkeypatch, drive)
    elif why == "none chosen":
        settings.SYNC_DIR = None
    else:
        _lose_folder(settings)
    services.keep_pictures()
    assert _files(here) == {}
    assert _logged(caplog) == []


def test_the_folder_may_change_during_a_run_and_the_next_file_comes_from_the_new_one(
    drive: Path, here: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add()
    drop_copies()
    expected = _files(drive)
    old, new = Path(settings.SYNC_DIR), Path(settings.SYNC_DIR).with_name("new")
    real = adapters.MediaFolder.read
    read_from: list[Path] = []

    def moving(self: adapters.MediaFolder, rel: str) -> bytes:
        data = real(self, rel)
        read_from.append(self.path.parent)
        if len(read_from) == 1:
            with changing_folder():  # refused at once while anybody holds the folder
                old.rename(new)
                settings.SYNC_DIR = new
        return data

    monkeypatch.setattr(adapters.MediaFolder, "read", moving)
    services.keep_pictures()
    assert read_from == [old, new]
    assert _files(here) == expected


def test_a_picture_of_the_other_machine_opens_here_with_the_folder_gone(
    drive: Path, settings: Any, tmp_path: Path
) -> None:
    row = _add()
    Machine.objects.all().delete()  # from here on this database is the other machine's
    sync.set_machine_name("desktop")
    settings.DATA_DIR = tmp_path / "desktop"
    settings.DATA_DIR.mkdir()
    services.keep_pictures()
    _lose_folder(settings)
    assert _opens(row)


def test_public_mode_has_no_list_of_every_image(drive: Path) -> None:
    row = _add()
    assert list(selectors.every_image(mode=PRIVATE)) == [row]
    assert list(selectors.every_image(mode=PUBLIC)) == []
