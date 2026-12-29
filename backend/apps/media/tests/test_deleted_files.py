"""Pictures deleted for good leave Google Drive and this machine
(docs/modules/media.md → Deleted for good)."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from hypothesis import HealthCheck, example, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, services
from apps.media.models import ContentType, Media
from apps.media.tests.factories import (
    T0,
    TEST_KEY,
    drop_copies,
    picture_bytes,
    private_picture,
    upload,
)
from apps.sync import hooks
from apps.sync import services as sync
from apps.sync.keys import identity_of
from apps.sync.models import Conflict, ConflictKind, Machine, OutgoingBundle, Tombstone
from apps.sync.services.lock import changing_folder
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, SyncChange, SyncOperation
from shared.ids import new_id
from shared.privacy import PrivacyMode
from shared.sync_folder import write_sync_folder
from tests.helpers import FakeClock, make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
MEDIA_ENTITY = "media.media"
DAY = timedelta(days=1)
AFTER_WAIT = T0 + 30 * DAY
TRASH_URL = "/admin/trash/"
CONFIRM_DELETE_URL = "/admin/trash/delete/confirm/"
CONFIRM_EMPTY_URL = "/admin/trash/empty/confirm/"

pytestmark = pytest.mark.django_db


@pytest.fixture
def here(drive: Path, settings: Any) -> Path:
    """Where this machine keeps its picture copies."""
    return Path(settings.DATA_DIR) / "media"


def _files(root: Path) -> set[str]:
    """Every file below `root`, as POSIX relative paths; empty when `root` does not exist."""
    if not root.exists():
        return set()
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _dirs(root: Path) -> set[str]:
    """Every directory below `root`, as POSIX relative paths."""
    if not root.exists():
        return set()
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_dir()}


def _paths(*rows: Media) -> set[str]:
    return {fn(row) for row in rows for fn in (services.original_path, services.small_path)}


def _add(entry_id: UUID, *, color: str = "red", data: bytes | None = None) -> Media:
    [row] = services.add_media(
        entry_id,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color=color) if data is None else data)],
        now=T0,
    )
    return row


def _lose_folder(settings: Any) -> None:
    settings.SYNC_DIR = None
    write_sync_folder(Path(settings.DATA_DIR), Path(settings.DATA_DIR).parent / "gone")


def _send_and_advance(monkeypatch: pytest.MonkeyPatch, *, at: datetime = AFTER_WAIT) -> None:
    """Push waiting deletes at `T0` and advance `vault.clock` to `at`."""
    sync.push(now=T0)
    monkeypatch.setattr(vault, "clock", FakeClock(at))


# --- Walk-throughs 1 to 5 (real files in both homes) ----------------------------------


def test_walkthrough_1_and_5_purged_story_with_two_pictures_clears_after_30_days(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story_a = make_fiction("Truyện A")
    story_b = make_fiction("Truyện B")
    pic1 = _add(story_a.pk, color="red")
    pic2 = _add(story_a.pk, color="blue")
    kept = _add(story_b.pk, color="green")

    vault.trash_entry(story_a.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story_a.pk, mode=PRIVATE)
    sync.push(now=T0)

    # Before 30 days, every file stays in both homes.
    monkeypatch.setattr(vault, "clock", FakeClock(T0 + 29 * DAY))
    hooks.run_after_sync()
    assert _files(drive) == _paths(pic1, pic2, kept)
    assert _files(here) == _paths(pic1, pic2, kept)

    # After 30 days, both files of both pictures are gone from Drive and this machine.
    monkeypatch.setattr(vault, "clock", FakeClock(AFTER_WAIT))
    hooks.run_after_sync()

    assert _files(drive) == _paths(kept)
    assert _files(here) == _paths(kept)
    # Month folders are never removed.
    assert "2026-12" in _dirs(drive)
    assert "2026-12" in _dirs(here)


def test_walkthrough_2_single_picture_purged_from_trash_clears_both_homes(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện hai ảnh")
    gone = _add(story.pk, color="red")
    stay = _add(story.pk, color="blue")

    services.trash_media(gone.pk, mode=PRIVATE, now=T0)
    services.purge_media(gone.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    services.delete_files_of_deleted()

    assert _files(drive) == _paths(stay)
    assert _files(here) == _paths(stay)


def test_walkthrough_3_trashed_and_restored_entry_or_picture_keeps_every_file(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story_trashed = make_fiction("Truyện trong thùng rác")
    story_pic_trashed = make_fiction("Truyện có ảnh trong thùng rác")
    nsfw_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)

    entry_pic = _add(story_trashed.pk, color="red")
    solo_pic = _add(story_pic_trashed.pk, color="blue")
    nsfw_pic = _add(nsfw_story.pk, data=private_picture())
    expected = _paths(entry_pic, solo_pic, nsfw_pic)

    vault.trash_entry(story_trashed.pk, mode=PRIVATE, now=T0)
    services.trash_media(solo_pic.pk, mode=PRIVATE, now=T0)
    vault.trash_entry(nsfw_story.pk, mode=PRIVATE, now=T0)
    _send_and_advance(monkeypatch)

    services.delete_files_of_deleted()
    assert _files(drive) == expected
    assert _files(here) == expected

    # Restoring brings everything back with all files intact and readable.
    vault.restore_entry(story_trashed.pk, mode=PRIVATE, now=T0 + timedelta(minutes=1))
    services.restore_media(solo_pic.pk, mode=PRIVATE)
    vault.restore_entry(nsfw_story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=1))

    services.delete_files_of_deleted()
    assert _files(drive) == expected
    assert _files(here) == expected
    assert services.read_picture(entry_pic.pk, mode=PRIVATE, small=False).data == picture_bytes(
        color="red"
    )
    assert services.read_picture(solo_pic.pk, mode=PRIVATE, small=False).data == picture_bytes(
        color="blue"
    )


def test_walkthrough_4_folder_gone_or_unreadable_keeps_copies_logs_oserror_and_finishes(
    drive: Path,
    here: Path,
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    story = make_fiction("Truyện mất Drive")
    pic = _add(story.pk)
    services.trash_media(pic.pk, mode=PRIVATE, now=T0)
    services.purge_media(pic.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    # Drive folder gone (`SyncFolderFailed`): local copies stay and media stays silent.
    saved_sync_dir = settings.SYNC_DIR
    _lose_folder(settings)
    with caplog.at_level(logging.WARNING, logger="media"):
        services.delete_files_of_deleted()
    assert _files(drive) == _paths(pic)
    assert _files(here) == _paths(pic)
    assert [r for r in caplog.records if r.name.startswith("media")] == []

    # Folder back, but unreadable (`OSError` listing `PV-Media`): nothing deleted, logs type only.
    settings.SYNC_DIR = saved_sync_dir
    real_names = adapters.MediaFolder.names

    def refuse_names(self: adapters.MediaFolder) -> set[str]:
        raise PermissionError(f"synthetic Drive offline at {self.path}")

    monkeypatch.setattr(adapters.MediaFolder, "names", refuse_names)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="media"):
        services.delete_files_of_deleted()
    assert _files(drive) == _paths(pic)
    assert _files(here) == _paths(pic)
    assert "PermissionError" in caplog.text
    for secret in ("PV-Media", str(drive), str(here), identity_of(TEST_KEY)):
        assert secret not in caplog.text

    # Next run with Drive back finishes both homes.
    monkeypatch.setattr(adapters.MediaFolder, "names", real_names)
    services.delete_files_of_deleted()
    assert _files(drive) == set()
    assert _files(here) == set()


def test_unreadable_local_folder_deletes_nothing_and_logs_error_type_without_path(
    drive: Path,
    here: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    story = make_fiction("Truyện lỗi thư mục máy này")
    pic = _add(story.pk)
    services.trash_media(pic.pk, mode=PRIVATE, now=T0)
    services.purge_media(pic.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    def refuse_local_names(self: adapters.LocalPictures) -> set[str]:
        raise PermissionError(f"synthetic local lock at {self.path}")

    monkeypatch.setattr(adapters.LocalPictures, "names", refuse_local_names)
    with caplog.at_level(logging.WARNING, logger="media"):
        services.delete_files_of_deleted()

    assert _files(drive) == _paths(pic)
    assert _files(here) == _paths(pic)
    assert "PermissionError" in caplog.text
    for secret in ("PV-Media", str(drive), str(here), identity_of(TEST_KEY)):
        assert secret not in caplog.text


def test_emptying_trash_clears_files_of_purged_entries_and_pictures(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_story = make_fiction("Truyện sống")
    trashed_story = make_fiction("Truyện dọn rác")
    kept_pic = _add(live_story.pk, color="red")
    trashed_pic = _add(live_story.pk, color="blue")
    _add(trashed_story.pk, color="green")

    services.trash_media(trashed_pic.pk, mode=PRIVATE, now=T0)
    vault.trash_entry(trashed_story.pk, mode=PRIVATE, now=T0)
    vault.empty_trash(mode=PRIVATE)
    services.empty_media_trash(mode=PRIVATE)
    _send_and_advance(monkeypatch)

    services.delete_files_of_deleted()
    assert _files(drive) == _paths(kept_pic)
    assert _files(here) == _paths(kept_pic)


# --- What must always be kept (strict names, no delete, row exists again) -------------


def test_keeps_unknown_files_non_month_dirs_tmp_files_and_folders_named_like_files(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deleted_story = make_fiction("Truyện xóa thật")
    deleted_pic = _add(deleted_story.pk)
    vault.trash_entry(deleted_story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(deleted_story.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    # A file with no row and no delete (e.g., record not synced yet from the other machine).
    unrecorded_id = new_id()
    # Another deleted id whose file path is actually a folder, or sits in a non-month dir.
    folder_deleted_id = new_id()
    Tombstone.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=folder_deleted_id,
        rev=new_id(),
        deleted_at=T0,
        took=[],
    )

    extras_files = {
        f"2026-12/{unrecorded_id}.age",
        f"2026-12/{unrecorded_id}.small.age",
        "2026-12/notes.txt",
        "2026-12/x.age",
        f"2026-12/{deleted_pic.pk}.age.tmp",
        f"2026-12/.{deleted_pic.pk}.age.tmp",
        f"not-a-month/{deleted_pic.pk}.age",
        f"2026-13/{deleted_pic.pk}.age",
        f"2026-00/{deleted_pic.pk}.age",
        "top-level.txt",
    }
    folder_with_file_name = f"2026-12/{folder_deleted_id}.age"

    for root in (drive, here):
        for rel in extras_files:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic keep")
        (root / folder_with_file_name).mkdir(parents=True, exist_ok=True)
        (root / folder_with_file_name / "inside.txt").write_bytes(b"keep folder content")

    services.delete_files_of_deleted()

    expected_files = extras_files | {f"{folder_with_file_name}/inside.txt"}
    assert _files(drive) == expected_files
    assert _files(here) == expected_files
    assert (drive / folder_with_file_name).is_dir()
    assert (here / folder_with_file_name).is_dir()


def test_adapter_delete_rejects_bad_names_and_folders_and_ignores_missing(
    drive: Path, here: Path
) -> None:
    valid = f"2026-12/{new_id()}.age"
    valid_small = f"2026-12/{new_id()}.small.age"
    folder = adapters.media_folder()
    local = adapters.local_pictures()

    # Missing file is treated as done.
    folder.delete(valid)
    local.delete(valid_small)

    # Non-picture names are refused.
    for bad in (
        "2026-12/notes.txt",
        "2026-12/x.age",
        f"not-a-month/{new_id()}.age",
        f"2026-13/{new_id()}.age",
        f"2026-12/{new_id()}.age.tmp",
        f"../2026-12/{new_id()}.age",
        f"2026-12/{new_id()}.age\n",
    ):
        with pytest.raises(ValueError, match="Not a picture file name"):
            folder.delete(bad)
        with pytest.raises(ValueError, match="Not a picture file name"):
            local.delete(bad)

    # A folder with a valid picture file name is never removed.
    for home, root in ((folder, drive), (local, here)):
        as_dir = root / valid
        as_dir.mkdir(parents=True, exist_ok=True)
        with pytest.raises(IsADirectoryError):
            home.delete(valid)
        assert as_dir.is_dir()


def test_deleted_id_that_has_a_row_again_is_kept(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện lấy lại ảnh")
    pic = _add(story.pk)
    # Historical final tombstones exist for this id, yet the row is back in Media.
    SyncChange.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=pic.pk,
        base_rev=pic.rev,
        rev=new_id(),
        operation=SyncOperation.TOMBSTONE,
        sent_at=T0,
        bundle=1,
        took=[],
    )
    Tombstone.objects.create(
        entity=MEDIA_ENTITY,
        entity_id=pic.pk,
        rev=new_id(),
        deleted_at=T0,
        took=[],
    )
    monkeypatch.setattr(vault, "clock", FakeClock(AFTER_WAIT))

    services.delete_files_of_deleted()

    assert _files(drive) == _paths(pic)
    assert _files(here) == _paths(pic)


def test_row_reappearing_just_before_delete_keeps_its_files(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện đua nhau")
    pic = _add(story.pk)
    saved_fields = {
        "id": pic.pk,
        "entry": story,
        "is_primary": False,
        "content_type": ContentType.PNG,
        "size": pic.size,
        "width": pic.width,
        "height": pic.height,
        "sha256": pic.sha256,
        "created_at": pic.created_at,
        "rev": new_id(),
    }
    services.trash_media(pic.pk, mode=PRIVATE, now=T0)
    services.purge_media(pic.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    real_deleted_ids = sync.deleted_ids

    def reappear_during_lookup(entity: str, ids: Any, *, now: datetime) -> set[UUID]:
        result = real_deleted_ids(entity, ids, now=now)
        if pic.pk in result and not Media.objects.filter(pk=pic.pk).exists():
            Media.objects.create(**saved_fields)
        return result

    monkeypatch.setattr(sync, "deleted_ids", reappear_during_lookup)
    services.delete_files_of_deleted()

    assert _files(drive) == _paths(pic)
    assert _files(here) == _paths(pic)


# --- Partial failures, logging, sync off, no-candidate queries, Drive-only ------------


def test_one_undeletable_file_keeps_that_ids_copies_clears_others_and_logs_safely(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    story = make_fiction("Truyện lỗi một tệp")
    stuck = _add(story.pk, color="red")
    _add(story.pk, color="blue")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    blocked_rel = services.original_path(stuck)
    real_delete = adapters.MediaFolder.delete

    def block_one(self: adapters.MediaFolder, rel: str) -> None:
        if rel == blocked_rel:
            raise PermissionError(f"synthetic lock on {self.path / rel}")
        real_delete(self, rel)

    monkeypatch.setattr(adapters.MediaFolder, "delete", block_one)
    with caplog.at_level(logging.WARNING, logger="media"):
        services.delete_files_of_deleted()

    # The other image is gone from both homes; the other Drive file of `stuck` went too;
    # `stuck`'s local copies stay because Drive failed for `stuck`.
    assert _files(drive) == {blocked_rel}
    assert _files(here) == _paths(stuck)

    assert str(stuck.pk) in caplog.text
    assert "PermissionError" in caplog.text
    for forbidden in ("PV-Media", "2026-12", ".age", str(drive), str(here), identity_of(TEST_KEY)):
        assert forbidden not in caplog.text

    # Next run without the lock finishes the remaining files.
    monkeypatch.setattr(adapters.MediaFolder, "delete", real_delete)
    services.delete_files_of_deleted()
    assert _files(drive) == set()
    assert _files(here) == set()


def test_one_undeletable_local_copy_clears_others_logs_safely_and_retries(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    story = make_fiction("Truyện lỗi bản máy này")
    stuck = _add(story.pk, color="red")
    _add(story.pk, color="blue")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    blocked_rel = services.small_path(stuck)
    real_delete = adapters.LocalPictures.delete

    def block_one(self: adapters.LocalPictures, rel: str) -> None:
        if rel == blocked_rel:
            raise PermissionError(f"synthetic local lock on {self.path / rel}")
        real_delete(self, rel)

    monkeypatch.setattr(adapters.LocalPictures, "delete", block_one)
    with caplog.at_level(logging.WARNING, logger="media"):
        services.delete_files_of_deleted()

    assert _files(drive) == set()
    assert _files(here) == {blocked_rel}
    assert str(stuck.pk) in caplog.text
    assert "PermissionError" in caplog.text
    for forbidden in ("PV-Media", "2026-12", ".age", str(drive), str(here), identity_of(TEST_KEY)):
        assert forbidden not in caplog.text

    monkeypatch.setattr(adapters.LocalPictures, "delete", real_delete)
    services.delete_files_of_deleted()
    assert _files(here) == set()


def test_folder_may_change_during_run_and_is_never_held(
    drive: Path, here: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện đổi thư mục")
    _add(story.pk, color="red")
    _add(story.pk, color="blue")
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    old = Path(settings.SYNC_DIR)
    new = old.with_name("new-drive")
    real_delete = adapters.MediaFolder.delete
    deleted_from: list[Path] = []

    def moving(self: adapters.MediaFolder, rel: str) -> None:
        real_delete(self, rel)
        deleted_from.append(self.path.parent)
        if len(deleted_from) == 1:
            with changing_folder():  # fails immediately if the run holds the folder lock
                old.rename(new)
                settings.SYNC_DIR = new

    monkeypatch.setattr(adapters.MediaFolder, "delete", moving)
    services.delete_files_of_deleted()

    assert deleted_from[0] == old
    assert all(path == new for path in deleted_from[1:])
    assert _files(new / "PV-Media") == set()
    assert _files(here) == set()


def test_nsfw_live_picture_is_kept_and_purged_nsfw_picture_is_removed(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept_story = make_fiction("Truyện sống CANARY-PRIVATE", nsfw=True)
    purged_story = make_fiction("Truyện xóa CANARY-PRIVATE", nsfw=True)
    kept_pic = _add(kept_story.pk, data=private_picture(color="red"))
    _add(purged_story.pk, data=private_picture(color="blue"))

    vault.trash_entry(purged_story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(purged_story.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    services.delete_files_of_deleted()

    assert _files(drive) == _paths(kept_pic)
    assert _files(here) == _paths(kept_pic)


def test_sync_not_turned_on_deletes_nothing(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện chưa bật đồng bộ")
    pic = _add(story.pk)
    services.trash_media(pic.pk, mode=PRIVATE, now=T0)
    services.purge_media(pic.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)
    Machine.objects.all().delete()

    def forbid() -> adapters.MediaFolder:
        raise AssertionError("sync folder must not be touched when sync is off")

    monkeypatch.setattr(adapters, "media_folder", forbid)
    services.delete_files_of_deleted()

    assert _files(drive) == _paths(pic)
    assert _files(here) == _paths(pic)


def test_second_run_and_no_candidate_skip_delete_queries(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện đủ hàng")
    kept = _add(story.pk, color="red")
    gone = _add(story.pk, color="blue")
    services.trash_media(gone.pk, mode=PRIVATE, now=T0)
    services.purge_media(gone.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)

    services.delete_files_of_deleted()
    assert _files(drive) == _paths(kept)
    assert _files(here) == _paths(kept)

    # Second run: every remaining file has a row -> no call and no query for deletes.
    def forbid_deleted_ids(entity: str, ids: Any, *, now: datetime) -> set[UUID]:
        raise AssertionError("deleted_ids should not be called without candidates")

    monkeypatch.setattr(sync, "deleted_ids", forbid_deleted_ids)
    with CaptureQueriesContext(connection) as queries:
        services.delete_files_of_deleted()
    sql = " ".join(q["sql"] for q in queries)
    assert "syncchange" not in sql.lower()
    assert "tombstone" not in sql.lower()
    assert _files(drive) == _paths(kept)
    assert _files(here) == _paths(kept)


def test_machine_without_local_copy_still_clears_drive(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện không có bản máy này")
    pic = _add(story.pk)
    services.trash_media(pic.pk, mode=PRIVATE, now=T0)
    services.purge_media(pic.pk, mode=PRIVATE)
    _send_and_advance(monkeypatch)
    drop_copies()
    assert not here.exists()

    services.delete_files_of_deleted()

    assert _files(drive) == set()
    assert not here.exists()


def test_after_sync_runs_delete_before_keep_and_isolates_failures(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    order: list[str] = []

    def record_delete() -> None:
        order.append("delete")

    def record_keep() -> None:
        order.append("keep")

    monkeypatch.setattr(services, "delete_files_of_deleted", record_delete)
    monkeypatch.setattr(services, "keep_pictures", record_keep)
    hooks.run_after_sync()
    assert order == ["delete", "keep"]

    # Delete failing does not stop keep_pictures.
    order.clear()

    def failing_delete() -> None:
        order.append("delete")
        raise RuntimeError(f"synthetic delete failure at {drive}")

    monkeypatch.setattr(services, "delete_files_of_deleted", failing_delete)
    with caplog.at_level(logging.ERROR, logger="media"):
        hooks.run_after_sync()
    assert order == ["delete", "keep"]
    assert "RuntimeError" in caplog.text
    assert str(drive) not in caplog.text

    # keep_pictures failing does not undo delete_files_of_deleted or crash run_after_sync.
    order.clear()
    monkeypatch.setattr(services, "delete_files_of_deleted", record_delete)

    def failing_keep() -> None:
        order.append("keep")
        raise ValueError("synthetic keep failure")

    monkeypatch.setattr(services, "keep_pictures", failing_keep)
    hooks.run_after_sync()
    assert order == ["delete", "keep"]


# --- Property test (Hypothesis) -------------------------------------------------------


@hypothesis_settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@example(
    items=[
        (
            False,
            False,
            True,
            True,
            True,
            True,
            False,
            [("outbox_30d", False, False), ("outbox_unsent", False, False)],
        ),
        (
            False,
            False,
            True,
            True,
            True,
            True,
            False,
            [("outbox_30d", False, False), ("outbox_waiting_bundle", False, False)],
        ),
        (
            False,
            False,
            True,
            True,
            True,
            True,
            False,
            [("outbox_unsent", False, False), ("tombstone_received", False, False)],
        ),
        (
            False,
            False,
            True,
            True,
            True,
            True,
            False,
            [
                ("outbox_shared_owner_took_30d", False, False),
                ("outbox_shared_owner_waiting_no_took", False, False),
            ],
        ),
    ]
)
@given(
    items=st.lists(
        st.tuples(
            st.booleans(),  # has_row
            st.booleans(),  # row_trashed
            st.booleans(),  # on_drive_orig
            st.booleans(),  # on_drive_small
            st.booleans(),  # on_here_orig
            st.booleans(),  # on_here_small
            st.booleans(),  # direct open conflict
            st.lists(
                st.tuples(
                    st.sampled_from(
                        [
                            "outbox_unsent",
                            "outbox_waiting_bundle",
                            "outbox_no_bundle_old",
                            "outbox_29d",
                            "outbox_30d",
                            "tombstone_received",
                            "tombstone_replayed_own",
                            "outbox_took_29d",
                            "outbox_took_30d",
                            "outbox_shared_owner_took_30d",
                            "outbox_shared_owner_waiting_no_took",
                            "tombstone_took_received",
                        ]
                    ),
                    st.booleans(),  # owner_conflict (for took cases)
                    st.booleans(),  # owner_present (for took cases)
                ),
                min_size=0,
                max_size=3,
            ),
        ),
        min_size=1,
        max_size=6,
    )
)
def test_property_deleted_file_never_belongs_to_a_row_and_always_to_a_final_delete(
    drive: Path,
    here: Path,
    monkeypatch: pytest.MonkeyPatch,
    items: list[tuple[bool, bool, bool, bool, bool, bool, bool, list[tuple[str, bool, bool]]]],
) -> None:
    now = AFTER_WAIT
    monkeypatch.setattr(vault, "clock", FakeClock(now))
    for root in (drive, here):
        if root.exists():
            for path in sorted(root.rglob("*"), reverse=True):
                if path.is_file():
                    path.unlink()
    Media.objects.all().delete()
    SyncChange.objects.all().delete()
    Tombstone.objects.all().delete()
    Conflict.objects.all().delete()
    OutgoingBundle.objects.all().delete()

    story = make_fiction("Truyện kiểm thử thuộc tính")
    has_row_ids: set[UUID] = set()
    final_delete_ids: set[UUID] = set()
    before_drive: dict[str, UUID] = {}
    before_here: dict[str, UUID] = {}
    next_bundle = 1

    for (
        idx,
        (
            has_row,
            row_trashed,
            on_drive_orig,
            on_drive_small,
            on_here_orig,
            on_here_small,
            direct_conflict,
            deletes,
        ),
    ) in enumerate(items):
        media_id = new_id()
        shared_owner = new_id()
        orig_rel = f"2026-12/{media_id}.age"
        small_rel = f"2026-12/{media_id}.small.age"
        if has_row:
            has_row_ids.add(media_id)
            Media.objects.create(
                id=media_id,
                entry=story,
                is_primary=False,
                content_type=ContentType.PNG,
                size=10,
                width=4,
                height=4,
                sha256=f"{idx:064x}",
                created_at=T0,
                deleted_at=T0 if row_trashed else None,
            )
        if direct_conflict:
            Conflict.objects.create(
                entity=MEDIA_ENTITY,
                entity_id=media_id,
                kind=ConflictKind.DELETED_HERE,
                machine="laptop",
                sequence=1,
                incoming='{"operation":"upsert"}',
                detected_at=now - 31 * DAY,
            )

        has_received = False
        has_own_waiting = False
        waiting_owners: set[UUID] = set()
        final_own_direct = False
        final_own_took_owners: list[UUID] = []

        for d_idx, (delete_src, owner_conflict, owner_present) in enumerate(deletes):
            is_shared = delete_src in {
                "outbox_shared_owner_took_30d",
                "outbox_shared_owner_waiting_no_took",
            }
            is_took = delete_src in {
                "outbox_took_29d",
                "outbox_took_30d",
                "tombstone_took_received",
            }
            if is_shared:
                owner_id = shared_owner
                owner_ok = True
            else:
                owner_id = (
                    make_fiction(f"Truyện giữ {idx}-{d_idx}").pk
                    if (is_took and owner_present)
                    else new_id()
                )
                if is_took and owner_conflict:
                    Conflict.objects.create(
                        entity=ENTRY_ENTITY,
                        entity_id=owner_id,
                        kind=ConflictKind.DELETED_HERE,
                        machine="laptop",
                        sequence=1,
                        incoming='{"operation":"upsert"}',
                        detected_at=now - 31 * DAY,
                    )
                owner_ok = (not is_took) or (not owner_conflict and not owner_present)

            if delete_src == "outbox_unsent":
                SyncChange.objects.create(
                    entity=MEDIA_ENTITY,
                    entity_id=media_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=None,
                    bundle=None,
                    took=[],
                )
                has_own_waiting = True
            elif delete_src == "outbox_waiting_bundle":
                seq = next_bundle
                next_bundle += 1
                SyncChange.objects.create(
                    entity=MEDIA_ENTITY,
                    entity_id=media_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=now - 40 * DAY,
                    bundle=seq,
                    took=[],
                )
                OutgoingBundle.objects.create(sequence=seq, data=b"x", created_at=now - 40 * DAY)
                has_own_waiting = True
            elif delete_src == "outbox_no_bundle_old":
                SyncChange.objects.create(
                    entity=MEDIA_ENTITY,
                    entity_id=media_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=now - 31 * DAY,
                    bundle=None,
                    took=[],
                )
            elif delete_src == "outbox_29d":
                seq = next_bundle
                next_bundle += 1
                SyncChange.objects.create(
                    entity=MEDIA_ENTITY,
                    entity_id=media_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=now - 29 * DAY,
                    bundle=seq,
                    took=[],
                )
                has_own_waiting = True
            elif delete_src == "outbox_30d":
                seq = next_bundle
                next_bundle += 1
                SyncChange.objects.create(
                    entity=MEDIA_ENTITY,
                    entity_id=media_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=now - 30 * DAY,
                    bundle=seq,
                    took=[],
                )
                final_own_direct = True
            elif delete_src == "tombstone_received":
                if not Tombstone.objects.filter(entity=MEDIA_ENTITY, entity_id=media_id).exists():
                    Tombstone.objects.create(
                        entity=MEDIA_ENTITY,
                        entity_id=media_id,
                        rev=new_id(),
                        deleted_at=now,
                        took=[],
                    )
                    has_received = True
            elif delete_src == "tombstone_replayed_own":
                if not Tombstone.objects.filter(entity=MEDIA_ENTITY, entity_id=media_id).exists():
                    rev = new_id()
                    seq = next_bundle
                    next_bundle += 1
                    Tombstone.objects.create(
                        entity=MEDIA_ENTITY, entity_id=media_id, rev=rev, deleted_at=now, took=[]
                    )
                    SyncChange.objects.create(
                        entity=MEDIA_ENTITY,
                        entity_id=media_id,
                        base_rev=new_id(),
                        rev=rev,
                        operation=SyncOperation.TOMBSTONE,
                        sent_at=now - 5 * DAY,
                        bundle=seq,
                        took=[],
                    )
                    has_own_waiting = True
            elif delete_src == "outbox_took_29d":
                seq = next_bundle
                next_bundle += 1
                SyncChange.objects.create(
                    entity=ENTRY_ENTITY,
                    entity_id=owner_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=now - 29 * DAY,
                    bundle=seq,
                    took=[{"entity": MEDIA_ENTITY, "id": str(media_id), "rev": str(new_id())}],
                )
                waiting_owners.add(owner_id)
                has_own_waiting = True
            elif delete_src in {"outbox_took_30d", "outbox_shared_owner_took_30d"}:
                seq = next_bundle
                next_bundle += 1
                SyncChange.objects.create(
                    entity=ENTRY_ENTITY,
                    entity_id=owner_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=now - 30 * DAY,
                    bundle=seq,
                    took=[{"entity": MEDIA_ENTITY, "id": str(media_id), "rev": str(new_id())}],
                )
                if owner_ok:
                    final_own_took_owners.append(owner_id)
            elif delete_src == "outbox_shared_owner_waiting_no_took":
                SyncChange.objects.create(
                    entity=ENTRY_ENTITY,
                    entity_id=owner_id,
                    base_rev=new_id(),
                    rev=new_id(),
                    operation=SyncOperation.TOMBSTONE,
                    sent_at=None,
                    bundle=None,
                    took=[],
                )
                waiting_owners.add(owner_id)
            elif delete_src == "tombstone_took_received":
                Tombstone.objects.create(
                    entity=ENTRY_ENTITY,
                    entity_id=owner_id,
                    rev=new_id(),
                    deleted_at=now,
                    took=[{"entity": MEDIA_ENTITY, "id": str(media_id), "revs": [str(new_id())]}],
                )
                if owner_ok:
                    has_received = True

        has_own_final = final_own_direct or any(
            owner not in waiting_owners for owner in final_own_took_owners
        )
        if not direct_conflict and (has_received or (has_own_final and not has_own_waiting)):
            final_delete_ids.add(media_id)

        for rel, flag, root, record in (
            (orig_rel, on_drive_orig, drive, before_drive),
            (small_rel, on_drive_small, drive, before_drive),
            (orig_rel, on_here_orig, here, before_here),
            (small_rel, on_here_small, here, before_here),
        ):
            if flag:
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"sealed")
                record[rel] = media_id

    services.delete_files_of_deleted()

    after_drive = _files(drive)
    after_here = _files(here)
    for before, after in ((before_drive, after_drive), (before_here, after_here)):
        removed = set(before) - after
        kept = after
        for rel in removed:
            media_id = before[rel]
            assert media_id not in has_row_ids
            assert media_id in final_delete_ids
        for rel in kept:
            media_id = before[rel]
            assert media_id in has_row_ids or media_id not in final_delete_ids


# --- Trash page admin confirmation questions ------------------------------------------


def test_trash_page_shows_spec_questions_for_entry_picture_and_all(drive: Path) -> None:
    story_without_pic = make_fiction("Truyện không ảnh")
    story_with_pic = make_fiction("Truyện có ảnh")
    pic = _add(story_with_pic.pk)
    vault.trash_entry(story_without_pic.pk, mode=PRIVATE, now=T0)
    services.trash_media(pic.pk, mode=PRIVATE, now=T0 + timedelta(minutes=1))

    owner = make_owner_client()
    unlock(owner)
    listing = owner.get(TRASH_URL).content.decode()

    def row_form(item_id: UUID) -> dict[str, str]:
        pattern = re.compile(
            rf'<form method="post" action="{re.escape(CONFIRM_DELETE_URL)}"[^>]*>(.*?)</form>',
            re.DOTALL,
        )
        for match in pattern.finditer(listing):
            body = match.group(1)
            if f'name="id" value="{item_id}"' in body:
                return dict(
                    re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', body)
                )
        raise AssertionError(f"confirm form for {item_id} not found")

    # Entry question carries the Google Drive wording even when the entry has no picture.
    entry_q = owner.post(CONFIRM_DELETE_URL, row_form(story_without_pic.pk)).content.decode()
    assert (
        "Xóa hẳn “Truyện không ảnh” (Truyện)? Mọi thứ thuộc về nó cũng mất, "
        "ảnh thì mất cả trên Google Drive và hai máy, không lấy lại được." in entry_q
    )

    # Picture question matches the spec word for word.
    pic_q = owner.post(CONFIRM_DELETE_URL, row_form(pic.pk)).content.decode()
    assert "Xóa hẳn ảnh này? Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in pic_q

    # Empty-all question matches the spec word for word.
    empty_q = owner.post(CONFIRM_EMPTY_URL, {"pv_mode": "PRIVATE"}).content.decode()
    assert (
        "Xóa hẳn cả 2 mục đang hiện trong Thùng rác (mọi trang)? "
        "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in empty_q
    )
