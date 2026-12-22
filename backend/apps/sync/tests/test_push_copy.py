"""A sealed post-push database copy via the OutgoingBundle transactional outbox
(docs/modules/sync.md → Slice 6)."""

from __future__ import annotations

import gzip
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connection, connections
from pytest_django.fixtures import Settings

from apps.fiction.selectors import list_fiction
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import make_fiction
from apps.knowledge.tests.factories import make_note
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.people.tests.factories import make_person
from apps.sync import adapters, bundle, services
from apps.sync.models import (
    BackupProblem,
    Conflict,
    ConflictKind,
    GiveUp,
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
)
from apps.sync.tests.fakes import FakeCipher, FakeKeys
from apps.sync.tests.laptop import (
    LAPTOP_ID,
    NOW,
    PRIVATE,
    SECRET,
    deliver,
    forget,
    fresh_sequence,
    item,
    record_now,
    with_rev,
)
from apps.sync.timer import SyncTimer
from apps.vault import internal
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, NameLanguage, SyncChange
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db(transaction=True)


def _unpack_backup(drive: Path, backup_name: str, dest: Path) -> None:
    sealed = (_backup_dir(drive) / backup_name).read_bytes()
    dest.write_bytes(gzip.decompress(adapters.unseal(sealed, SECRET)))


class _ProcessKill(BaseException):
    """Simulate a sudden process exit without being swallowed by `except Exception`."""


@pytest.fixture
def restore_files(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    settings.APP_PORT = 0
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return data_dir / "vault.sqlite3"


def _save_test_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as out:
        connection.ensure_connection()
        assert connection.connection is not None
        connection.connection.backup(out)


def _load_test_db(path: Path) -> None:
    """Go on with another copy of the database. A test that then plays the laptop names the
    row directly: the service never renames a machine its folder already knows."""
    with closing(sqlite3.connect(path)) as restored:
        connection.ensure_connection()
        assert connection.connection is not None
        restored.backup(connection.connection)


def _backup_dir(drive: Path) -> Path:
    return drive.parent / adapters.BACKUP_FOLDER_NAME


def _backup_names(drive: Path) -> list[str]:
    folder = _backup_dir(drive)
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _synced_snapshot() -> dict[str, list[dict[str, Any]]]:
    synced: dict[str, list[dict[str, Any]]] = {}
    for model in internal.synced_models():
        columns = [f.attname for f in model._meta.local_concrete_fields]
        pk = model._meta.pk.attname
        synced[model._meta.label_lower] = list(model._base_manager.order_by(pk).values(*columns))
    return synced


def _snapshot_state() -> dict[str, Any]:
    """Every synced table, the outbox, GiveUp, open conflicts, and Machine.sequence."""
    outbox = list(
        SyncChange.objects.order_by("id").values(
            "id", "entity", "entity_id", "base_rev", "rev", "operation",
            "created_at", "sent_at", "bundle",
        )
    )  # fmt: skip
    give_ups = list(
        GiveUp.objects.order_by("id").values(
            "id", "machine", "from_sequence", "before_sequence",
            "asked_at", "asked_in", "declared_in", "resent_in",
        )
    )  # fmt: skip
    open_conflicts = list(
        Conflict.objects.filter(closed_at__isnull=True)
        .order_by("id")
        .values(
            "id", "entity", "entity_id", "kind", "machine",
            "sequence", "local_rev", "incoming", "detected_at",
        )
    )  # fmt: skip
    machine = Machine.objects.get()
    return {
        "synced": _synced_snapshot(),
        "outbox": outbox,
        "give_ups": give_ups,
        "open_conflicts": open_conflicts,
        "sequence": machine.sequence,
        "fresh_from": machine.fresh_from,
        "last_push_at": machine.last_push_at,
    }


def _assert_matches_after_fresh_push(
    expected: dict[str, Any], *, fresh_seq: int, push_at: datetime
) -> None:
    after = _snapshot_state()
    fresh_give_ups = [
        row
        for row in after["give_ups"]
        if row["machine"] == "desktop"
        and row["from_sequence"] == expected["sequence"] + 1
        and row["before_sequence"] == fresh_seq
        and row["declared_in"] == fresh_seq
        and row["asked_at"] is None
        and row["asked_in"] is None
        and row["resent_in"] is None
    ]
    assert len(fresh_give_ups) == 1
    normalized = {
        **after,
        "give_ups": [row for row in after["give_ups"] if row != fresh_give_ups[0]],
        "sequence": expected["sequence"],
        "fresh_from": expected["fresh_from"],
        "last_push_at": expected["last_push_at"],
    }
    assert after["sequence"] == fresh_seq
    assert after["fresh_from"] == fresh_seq - 1
    assert after["last_push_at"] == push_at
    assert normalized == expected


def _close_thread_connections() -> None:
    """Close this worker thread's SQLite handle (Django skips `.close()` on `:memory:`)."""
    for conn in connections.all(initialized_only=True):
        if conn.connection is not None:
            conn.connection.close()
            conn.connection = None


def _lose_live_db(live_path: Path, empty_db: Path) -> None:
    """Replace the live DB file with a fresh empty installation of the same machine."""
    live_path.write_bytes(empty_db.read_bytes())
    with closing(sqlite3.connect(live_path)) as db, db:
        db.execute("UPDATE sync_machine SET machine_id = ?", [uuid4().hex])


def test_push_writes_one_backup_before_its_bundle_and_none_when_empty(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []

    class TrackedSync(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name.endswith(".age") and ".machine" not in name:
                events.append(f"bundle:{name}")
            super().write_new(name, data)

    class TrackedBackup(adapters.BackupFolder):
        def write_new(self, name: str, data: bytes) -> None:
            events.append(f"backup:{name}")
            super().write_new(name, data)

    monkeypatch.setattr(adapters, "sync_folder", lambda: TrackedSync(drive))
    monkeypatch.setattr(
        adapters,
        "backup_folder",
        lambda machine: TrackedBackup(_backup_dir(drive), machine=machine),
    )

    assert services.push(now=NOW) is None
    assert _backup_names(drive) == []
    assert events == []

    make_fiction("Truyện CANARY-PRIVATE")
    assert services.push(now=NOW) == 1
    names = _backup_names(drive)
    assert len(names) == 1
    assert events == [f"backup:{names[0]}", "bundle:desktop-000001.age"]
    assert not OutgoingBundle.objects.exists()
    assert services.backup_if_due(now=NOW) is None  # push copy counts as today's


def test_ask_alone_writes_one_backup_before_its_bundle(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deliver(drive, [])
    (drive / bundle.bundle_file_name("laptop", 3)).write_bytes(
        bundle.make_bundle([], machine="laptop", sequence=3, now=NOW, secret=SECRET)
    )
    services.pull(now=NOW)
    services.ask_resend(machine="laptop", sequence=2, now=NOW)
    events: list[str] = []

    class TrackedSync(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name.endswith(".age") and ".machine" not in name:
                events.append("bundle")
            super().write_new(name, data)

    class TrackedBackup(adapters.BackupFolder):
        def write_new(self, name: str, data: bytes) -> None:
            events.append("backup")
            super().write_new(name, data)

    monkeypatch.setattr(adapters, "sync_folder", lambda: TrackedSync(drive))
    monkeypatch.setattr(
        adapters,
        "backup_folder",
        lambda machine: TrackedBackup(_backup_dir(drive), machine=machine),
    )

    assert services.push(now=NOW) == 1
    assert events == ["backup", "bundle"]
    assert len(_backup_names(drive)) == 1
    assert not OutgoingBundle.objects.exists()
    sent = bundle.read_bundle((drive / "desktop-000001.age").read_bytes(), secret=SECRET)
    assert (sent.asks, sent.changes) == ({"laptop": 2}, [])


def _deliver_laptop_story(drive: Path, *, title: str = "Truyện máy kia CANARY-PRIVATE") -> UUID:
    temp = make_fiction(title, override=Sensitivity.PRIVATE)
    rec = record_now(ENTRY_ENTITY, temp.pk)
    assert rec is not None
    story_id, rev = temp.pk, temp.rev
    forget(story_id)
    deliver(drive, [item(ENTRY_ENTITY, story_id, base=None, rev=rev, record=rec)])
    assert services.apply_received(now=NOW) == 1
    return story_id


@pytest.mark.parametrize(
    "scenario",
    [
        "ordinary_edits",
        "laptop_record_edited_resent_purged",
        "laptop_record_edited_resent_twice",
        "deleted_there_story_with_images_kept_here",
        "both_edited_open_conflict",
        "unanswered_ask_and_send_back",
    ],
)
def test_restore_from_newest_push_backup_matches_live_database(
    restore_files: Path, drive: Path, scenario: str
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    _save_test_db(empty_db)
    t = NOW

    if scenario == "ordinary_edits":
        story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PRIVATE)
        vault.add_name(
            story.pk, mode=PRIVATE, text="Alias", language=NameLanguage.EN, primary=False, now=t
        )
        group = vault.create_group(mode=PRIVATE, name="Nhóm thử")
        tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag thử")
        vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=t)
        update_fiction(story.pk, mode=PRIVATE, now=t, changes={"chapter_count": 7})
        make_note("Ghi chú CANARY-PRIVATE", body="Nội dung CANARY-PRIVATE", nsfw=True, at=t)
        make_person("Người thử CANARY-PRIVATE")
        assert services.sync_now(now=t).sent == 1

    elif scenario == "laptop_record_edited_resent_purged":
        story_id = _deliver_laptop_story(drive)
        update_fiction(story_id, mode=PRIVATE, now=t, changes={"chapter_count": 3})
        assert services.sync_now(now=t).sent == 1
        deliver(drive, [], asks={"desktop": 1})
        assert services.sync_now(now=t + timedelta(seconds=1)).sent == 2
        vault.trash_entry(story_id, mode=PRIVATE, now=t + timedelta(seconds=2))
        vault.purge_entry(story_id, mode=PRIVATE)
        assert services.sync_now(now=t + timedelta(seconds=2)).sent == 3

    elif scenario == "laptop_record_edited_resent_twice":
        story_id = _deliver_laptop_story(drive)
        update_fiction(story_id, mode=PRIVATE, now=t, changes={"chapter_count": 4})
        assert services.sync_now(now=t).sent == 1
        deliver(drive, [], asks={"desktop": 1})
        assert services.sync_now(now=t + timedelta(seconds=1)).sent == 2
        deliver(drive, [], asks={"desktop": 2})
        assert services.sync_now(now=t + timedelta(seconds=2)).sent == 3

    elif scenario == "deleted_there_story_with_images_kept_here":
        story = make_fiction("Truyện có ảnh CANARY-PRIVATE", override=Sensitivity.PUBLIC)
        pics = media_services.add_media(
            story.pk,
            mode=PRIVATE,
            files=[upload(data=picture_bytes()), upload(data=private_picture())],
            private=False,
            now=t,
        )
        pic_revs = {pic.pk: pic.rev for pic in pics}
        assert services.sync_now(now=t).sent == 1
        story_rev_sent = Entry.objects.get(pk=story.pk).rev
        edited = update_fiction(story.pk, mode=PRIVATE, now=t, changes={"chapter_count": 5})
        del_rev = uuid4()
        deliver(
            drive,
            [
                item(
                    ENTRY_ENTITY,
                    story.pk,
                    base=story_rev_sent,
                    rev=del_rev,
                    record=None,
                    operation="tombstone",
                    took=[
                        {"entity": "media.media", "id": str(pk), "revs": [str(rev)]}
                        for pk, rev in pic_revs.items()
                    ],
                )
            ],
        )
        assert services.apply_received(now=t) == 1
        conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
        assert conflict.kind == ConflictKind.DELETED_THERE
        services.keep_here(
            conflict.pk, mode=PRIVATE, seen=services.Seen(here=edited.rev, there=del_rev), now=t
        )
        assert services.sync_now(now=t + timedelta(seconds=1)).sent == 2
        # Images travelled as they are: the same rev and the same marks.
        sent_two = bundle.read_bundle((drive / "desktop-000002.age").read_bytes(), secret=SECRET)
        sent_pics = {
            row["id"]: row["rev"] for row in sent_two.changes if row["entity"] == "media.media"
        }
        assert sent_pics == {str(pk): str(rev) for pk, rev in pic_revs.items()}
        for sent_pic in pics:
            pic = Media.objects.get(pk=sent_pic.pk)
            assert (pic.rev, pic.is_private, pic.is_primary) == (
                sent_pic.rev,
                False,
                sent_pic.is_primary,
            )

    elif scenario == "both_edited_open_conflict":
        story = make_fiction("Truyện xung đột CANARY-PRIVATE", override=Sensitivity.PUBLIC)
        assert services.sync_now(now=t).sent == 1
        shared = record_now(ENTRY_ENTITY, story.pk)
        assert shared is not None
        update_fiction(story.pk, mode=PRIVATE, now=t, changes={"chapter_count": 2})
        assert services.sync_now(now=t + timedelta(seconds=1)).sent == 2
        peer_rev = uuid4()
        shared["entry"]["rating"] = 9
        deliver(
            drive,
            [
                item(
                    ENTRY_ENTITY,
                    story.pk,
                    base=story.rev,
                    rev=peer_rev,
                    record=with_rev(shared, peer_rev),
                )
            ],
        )
        assert services.apply_received(now=t) == 1
        assert Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()
        make_fiction("Truyện mới khi xung đột đang mở CANARY-PRIVATE")
        assert services.sync_now(now=t + timedelta(seconds=2)).sent == 3

    elif scenario == "unanswered_ask_and_send_back":
        story = make_fiction("Truyện gửi lại CANARY-PRIVATE")
        assert services.sync_now(now=t).sent == 1
        rec = record_now(ENTRY_ENTITY, story.pk)
        assert rec is not None
        peer_rev = uuid4()
        rec["entry"]["rating"] = 5
        deliver(
            drive,
            [
                item(
                    ENTRY_ENTITY,
                    story.pk,
                    base=story.rev,
                    rev=peer_rev,
                    record=with_rev(rec, peer_rev),
                )
            ],
        )
        assert services.apply_received(now=t) == 1
        deliver(drive, [], gives_up=1)
        assert services.apply_received(now=t) == 1
        # Gap at laptop bundle 3 so desktop can ask for resend from 3.
        (drive / bundle.bundle_file_name("laptop", 4)).write_bytes(
            bundle.make_bundle([], machine="laptop", sequence=4, now=t, secret=SECRET)
        )
        services.pull(now=t)
        services.ask_resend(machine="laptop", sequence=3, now=t)
        assert services.push(now=t + timedelta(seconds=1)) == 2
        assert GiveUp.objects.filter(
            machine="laptop", from_sequence=3, before_sequence__isnull=True, asked_in=2
        ).exists()
        assert GiveUp.objects.filter(
            machine="laptop", from_sequence=1, before_sequence=2, asked_at__isnull=True, resent_in=2
        ).exists()

    assert not OutgoingBundle.objects.exists()
    expected = _snapshot_state()
    newest = services.list_backups()[0].name
    _lose_live_db(restore_files, empty_db)

    assert services.restore_backup(newest, now=t + timedelta(minutes=1))
    _load_test_db(restore_files)

    # The post-push backup still holds the committed OutgoingBundle row.
    waiting = OutgoingBundle.objects.get()
    assert waiting.sequence == expected["sequence"]
    assert str(waiting) == str(expected["sequence"])
    restored = _snapshot_state()
    fresh_seq = fresh_sequence(t + timedelta(minutes=1), known=expected["sequence"])
    assert restored["fresh_from"] == fresh_seq - 1
    assert {**restored, "fresh_from": expected["fresh_from"]} == expected
    assert not ReceivedBundle.objects.filter(machine="desktop").exists()

    result = services.sync_now(now=t + timedelta(minutes=1))
    assert not OutgoingBundle.objects.exists()
    assert result.sent == fresh_seq
    assert (result.received, result.applied) == (0, 0)
    fresh_bundle = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert (fresh_bundle.gives_up, fresh_bundle.changes) == (expected["sequence"] + 1, [])
    _assert_matches_after_fresh_push(
        expected, fresh_seq=fresh_seq, push_at=t + timedelta(minutes=1)
    )
    assert services.sync_now(now=t + timedelta(minutes=1)).sent is None


@pytest.mark.parametrize("later_backups_fail", [False, True], ids=["all-backups", "later-fail"])
@pytest.mark.parametrize("giving_up_mode", [False, True], ids=["normal-restore", "give-up-restore"])
def test_blocker_refused_bundle_then_hide_keeps_every_backup_consistent(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    later_backups_fail: bool,
    giving_up_mode: bool,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    _save_test_db(empty_db)
    story_x = make_fiction("Truyện X CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    story_y = make_fiction("Truyện Y CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1

    update_fiction(story_x.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 5})

    class RefuseBundleTwo(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000002.age":
                raise OSError("Drive refused bundle 2")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseBundleTwo(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=NOW)

    backup_after_refusal = Machine.objects.get().last_backup_name
    assert OutgoingBundle.objects.get().sequence == 2
    vault.set_sensitivity(story_y.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)

    class RefusingBackupFolder(adapters.BackupFolder):
        def write_new(self, name: str, data: bytes) -> None:
            raise OSError("backup folder unavailable")

    with monkeypatch.context() as patch:
        if later_backups_fail:
            patch.setattr(
                adapters,
                "backup_folder",
                lambda machine: RefusingBackupFolder(_backup_dir(drive), machine=machine),
            )
        assert services.sync_now(now=NOW).sent == 3

    b2 = bundle.read_bundle((drive / "desktop-000002.age").read_bytes(), secret=SECRET)
    b3 = bundle.read_bundle((drive / "desktop-000003.age").read_bytes(), secret=SECRET)
    assert {row["id"] for row in b2.changes} == {str(story_x.pk)}
    assert {row["id"] for row in b3.changes} == {str(story_y.pk)}

    live_synced = _synced_snapshot()
    live_revs = {
        (row["entity"], row["entity_id"], row["rev"]): row["bundle"]
        for row in SyncChange.objects.values("entity", "entity_id", "rev", "bundle")
    }
    backups_made = [name for name in _backup_names(drive) if name >= backup_after_refusal]
    assert backup_after_refusal in backups_made
    assert len(backups_made) == (1 if later_backups_fail else 3)

    restore_fn = services.restore_backup_giving_up if giving_up_mode else services.restore_backup
    for backup_name in backups_made:
        for aside in restore_files.parent.glob("vault.sqlite3.before-restore-*"):
            aside.unlink()
        _lose_live_db(restore_files, empty_db)
        assert restore_fn(backup_name, now=NOW)
        _load_test_db(restore_files)
        assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()
        result = services.sync_now(now=NOW)
        assert not OutgoingBundle.objects.exists()
        assert result.sent is not None
        assert (result.received, result.applied) == (0, 0)
        fresh = bundle.read_bundle(
            (drive / bundle.bundle_file_name("desktop", result.sent)).read_bytes(), secret=SECRET
        )
        assert fresh.changes == []
        assert services.sync_now(now=NOW).sent is None
        assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()
        assert _synced_snapshot() == live_synced
        assert not Conflict.objects.filter(closed_at__isnull=True).exists()
        assert not GiveUp.objects.filter(before_sequence__isnull=True).exists()
        assert not GiveUp.objects.exclude(machine="desktop").exists()
        assert all(
            row.declared_in == row.before_sequence
            and row.asked_at is None
            and row.asked_in is None
            and row.resent_in is None
            for row in GiveUp.objects.all()
        )
        assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
        restored_revs = {
            (row["entity"], row["entity_id"], row["rev"]): row["bundle"]
            for row in SyncChange.objects.values("entity", "entity_id", "rev", "bundle")
        }
        assert restored_revs == live_revs


@pytest.mark.parametrize("stop_at", ["after_step_3", "after_backup", "after_file"])
def test_stopped_during_delivery_sends_same_bytes_once_without_losing_edits(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, stop_at: str
) -> None:
    first = make_fiction("Bản đầu CANARY-PRIVATE")
    real_copy = adapters.database_copy

    class CrashBeforeBackup:
        def copy_to(self, path: Path) -> None:
            raise _ProcessKill("stopped after step 3")

        def is_intact(self, path: Path) -> bool:
            return real_copy.is_intact(path)

    class CrashBeforeWrite(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                raise OSError("stopped after backup")
            super().write_new(name, data)

    class CrashAfterWrite(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            super().write_new(name, data)
            if name == "desktop-000001.age":
                raise _ProcessKill("stopped after writing file")

    with monkeypatch.context() as patch:
        if stop_at == "after_step_3":
            patch.setattr(adapters, "database_copy", CrashBeforeBackup())
            with pytest.raises(_ProcessKill):
                services.push(now=NOW)
        elif stop_at == "after_backup":
            patch.setattr(adapters, "sync_folder", lambda: CrashBeforeWrite(drive))
            with pytest.raises(services.SyncFolderFailed):
                services.push(now=NOW)
        else:
            patch.setattr(adapters, "sync_folder", lambda: CrashAfterWrite(drive))
            with pytest.raises(_ProcessKill):
                services.push(now=NOW)

    waiting = OutgoingBundle.objects.get()
    assert waiting.sequence == 1
    committed_bytes = bytes(waiting.data)
    assert (drive / "desktop-000001.age").exists() == (stop_at == "after_file")
    assert len(_backup_names(drive)) == (0 if stop_at == "after_step_3" else 1)

    if stop_at == "after_file":
        # With no new edits, sync_now drops the waiting row and sends nothing twice.
        result = services.sync_now(now=NOW)
        assert result.sent is None
        assert not OutgoingBundle.objects.exists()
        assert (drive / "desktop-000001.age").read_bytes() == committed_bytes
        assert len(_backup_names(drive)) == 1
        return

    second = make_fiction("Bản sửa sau sự cố CANARY-PRIVATE")
    result = services.sync_now(now=NOW)
    assert result.sent == 2
    assert not OutgoingBundle.objects.exists()
    assert (drive / "desktop-000001.age").read_bytes() == committed_bytes
    b1 = bundle.read_bundle((drive / "desktop-000001.age").read_bytes(), secret=SECRET)
    b2 = bundle.read_bundle((drive / "desktop-000002.age").read_bytes(), secret=SECRET)
    assert {row["id"] for row in b1.changes} == {str(first.pk)}
    assert {row["id"] for row in b2.changes} == {str(second.pk)}
    assert services.sync_now(now=NOW).sent is None


@pytest.mark.parametrize("first_bundle", [True, False], ids=["bundle-1", "bundle-2"])
def test_disk_lost_after_backup_before_file_restore_delivers_bundle_n(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_bundle: bool,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(empty_db)
    _save_test_db(peer_db)

    first_story = make_fiction("Truyện một CANARY-PRIVATE")
    if first_bundle:
        crashed_seq = 1
    else:
        assert services.push(now=NOW) == 1
        _save_test_db(restore_files)
        _load_test_db(peer_db)
        Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
        assert services.sync_now(now=NOW).applied == 1
        _save_test_db(peer_db)
        _load_test_db(restore_files)
        update_fiction(first_story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 8})
        make_fiction("Truyện hai CANARY-PRIVATE")
        crashed_seq = 2

    crashed_name = bundle.bundle_file_name("desktop", crashed_seq)

    class CrashBeforeBundle(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == crashed_name:
                raise OSError("disk lost before bundle write")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: CrashBeforeBundle(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)

    assert not (drive / crashed_name).exists()
    expected_revs = dict(Entry.objects.values_list("pk", "rev"))
    expected_synced = _synced_snapshot()
    newest = services.list_backups()[0].name
    _lose_live_db(restore_files, empty_db)

    assert services.restore_backup(newest, now=NOW)
    _load_test_db(restore_files)
    assert not OutgoingBundle.objects.exists()

    fresh_seq = fresh_sequence(NOW, known=crashed_seq)
    result = services.sync_now(now=NOW)
    assert result.sent == fresh_seq
    assert not OutgoingBundle.objects.exists()
    assert not (drive / crashed_name).exists()
    resent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert resent.gives_up == crashed_seq

    _load_test_db(peer_db)
    if first_bundle:
        Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()
    assert dict(Entry.objects.values_list("pk", "rev")) == expected_revs
    assert _synced_snapshot() == expected_synced


def test_disk_lost_after_backup_before_ask_only_bundle_delivers_ask_on_sync(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    _save_test_db(empty_db)
    deliver(drive, [])
    (drive / bundle.bundle_file_name("laptop", 3)).write_bytes(
        bundle.make_bundle([], machine="laptop", sequence=3, now=NOW, secret=SECRET)
    )
    services.pull(now=NOW)
    services.ask_resend(machine="laptop", sequence=2, now=NOW)

    class CrashBeforeBundle(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                raise OSError("disk lost before ask bundle")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: CrashBeforeBundle(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)

    assert not (drive / "desktop-000001.age").exists()
    newest = services.list_backups()[0].name
    _lose_live_db(restore_files, empty_db)

    assert services.restore_backup(newest, now=NOW)
    _load_test_db(restore_files)
    assert not OutgoingBundle.objects.exists()

    fresh_seq = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == fresh_seq
    assert not OutgoingBundle.objects.exists()
    assert not (drive / "desktop-000001.age").exists()
    sent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert (sent.gives_up, sent.asks, sent.changes) == (1, {"laptop": 2}, [])

    _load_test_db(empty_db)
    # The laptop goes on: its identity file is already in the folder, so no naming here.
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID, sequence=3)
    assert services.sync_now(now=NOW).applied == 1
    assert GiveUp.objects.get(machine="laptop", before_sequence__isnull=True).from_sequence == 2
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


@pytest.mark.parametrize("other_process", ["sequence_moved", "outgoing_waiting"])
def test_another_process_pushing_between_steps_2_and_3_raises_sync_busy(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, other_process: str
) -> None:
    # Pre-create identity file so the first bundle encrypt is step 2's seal.
    services.push(now=NOW)
    story = make_fiction("Truyện đang đợi CANARY-PRIVATE")
    intervened = False

    class SimulateOtherProcess(FakeCipher):
        def encrypt(self, data: bytes, secret: str) -> bytes:
            nonlocal intervened
            if not intervened and b'"pv-sync"' in gzip.decompress(data):
                intervened = True
                if other_process == "sequence_moved":
                    Machine.objects.update(sequence=1)
                else:
                    OutgoingBundle.objects.create(sequence=1, data=b"other", created_at=NOW)
            return super().encrypt(data, secret)

    monkeypatch.setattr(adapters, "cipher", SimulateOtherProcess())
    with pytest.raises(services.SyncBusy):
        services.push(now=NOW)

    assert intervened
    assert SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()
    assert not (drive / "desktop-000001.age").exists()
    if other_process == "sequence_moved":
        assert Machine.objects.get().sequence == 1
        assert not OutgoingBundle.objects.exists()
    else:
        assert OutgoingBundle.objects.get().data == b"other"


@pytest.mark.parametrize("when", ["before_deliver", "race_on_write"])
def test_conflicting_bytes_at_bundle_n_raises_same_machine_name_and_keeps_row(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    make_fiction("Truyện của máy này CANARY-PRIVATE")
    other_bundle = bundle.make_bundle(
        [], machine="desktop", sequence=1, now=NOW + timedelta(seconds=5), secret=SECRET
    )

    if when == "before_deliver":

        class RefuseFirst(adapters.SyncFolder):
            def write_new(self, name: str, data: bytes) -> None:
                if name == "desktop-000001.age":
                    raise OSError("temporary offline")
                super().write_new(name, data)

        with monkeypatch.context() as patch:
            patch.setattr(adapters, "sync_folder", lambda: RefuseFirst(drive))
            with pytest.raises(services.SyncFolderFailed):
                services.push(now=NOW)

        (drive / "desktop-000001.age").write_bytes(other_bundle)
        extra = make_fiction("Bản sửa mới CANARY-PRIVATE")
        with pytest.raises(services.SameMachineName):
            services.sync_now(now=NOW)
        assert SyncChange.objects.filter(entity_id=extra.pk, sent_at__isnull=True).exists()
        assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.SAME_NAME
    else:

        class RaceOtherMachine(adapters.SyncFolder):
            def write_new(self, name: str, data: bytes) -> None:
                if name == "desktop-000001.age":
                    (self.path / name).write_bytes(other_bundle)
                super().write_new(name, data)

        monkeypatch.setattr(adapters, "sync_folder", lambda: RaceOtherMachine(drive))
        with pytest.raises(services.SameMachineName):
            services.push(now=NOW)

    assert OutgoingBundle.objects.get().sequence == 1
    assert (drive / "desktop-000001.age").read_bytes() == other_bundle


@pytest.mark.parametrize(
    "file_state",
    [
        "absent-delivers-and-replays",
        "same-bytes-already-there",
        "other-bundle-refuses",
        "damaged-file-reports-lost",
    ],
)
def test_restore_older_backup_while_live_db_has_waiting_row(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, file_state: str
) -> None:
    first = make_fiction("Trước bản sao lưu CANARY-PRIVATE")
    earlier = NOW - timedelta(days=1)
    assert services.push(now=earlier) == 1
    older_backup = services.list_backups()[0].name

    later = make_fiction("Chưa kịp ghi lên Drive CANARY-PRIVATE")

    class RefuseBundleTwo(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000002.age":
                raise OSError("offline before bundle 2")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseBundleTwo(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)

    assert not (drive / "desktop-000002.age").exists()
    waiting_bytes = bytes(OutgoingBundle.objects.get(sequence=2).data)
    _save_test_db(restore_files)

    if file_state == "other-bundle-refuses":
        other_bundle = bundle.make_bundle(
            [], machine="desktop", sequence=2, now=NOW + timedelta(seconds=5), secret=SECRET
        )
        (drive / "desktop-000002.age").write_bytes(other_bundle)
        before = restore_files.read_bytes()
        with pytest.raises(services.BackupError, match="tên máy"):
            services.restore_backup(older_backup, now=NOW)
        assert restore_files.read_bytes() == before
        assert (drive / "desktop-000002.age").read_bytes() == other_bundle
        return

    if file_state == "damaged-file-reports-lost":
        (drive / "desktop-000002.age").write_bytes(b"damaged bundle 2")
        before = restore_files.read_bytes()
        with pytest.raises(services.BackupError, match="000002"):
            services.restore_backup(older_backup, now=NOW)
        assert restore_files.read_bytes() == before
        assert (drive / "desktop-000002.age").read_bytes() == b"damaged bundle 2"
        choices: list[services.RestoreChoice] = []

        def confirm(choice: services.RestoreChoice) -> bool:
            choices.append(choice)
            return True

        assert services.restore_backup_giving_up(older_backup, now=NOW, confirm=confirm)
        assert choices[0].given_up == range(2, 3)
        return

    if file_state == "same-bytes-already-there":
        (drive / "desktop-000002.age").write_bytes(waiting_bytes)

    assert services.restore_backup(older_backup, now=NOW)
    assert (drive / "desktop-000002.age").read_bytes() == waiting_bytes
    _load_test_db(restore_files)
    assert set(Entry.objects.values_list("pk", flat=True)) == {first.pk, later.pk}
    fresh_seq = fresh_sequence(NOW, known=2)
    assert services.sync_now(now=NOW).sent == fresh_seq
    assert (
        bundle.read_bundle(
            (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
        ).changes
        == []
    )
    assert services.sync_now(now=NOW).sent is None
    assert not OutgoingBundle.objects.exists()


def test_restore_handles_live_database_without_outgoing_bundle_table(
    restore_files: Path, drive: Path
) -> None:
    story = make_fiction("Truyện cũ CANARY-PRIVATE")
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    with closing(sqlite3.connect(restore_files)) as db, db:
        db.execute("DROP TABLE sync_outgoingbundle")

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert Entry.objects.filter(pk=story.pk).exists()


def test_waiting_bundle_n_is_delivered_even_when_n_plus_2_exists_without_n_plus_1(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_fiction("Gói một CANARY-PRIVATE")

    class RefuseBundleOne(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                raise OSError("temporary failure")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseBundleOne(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)

    waiting_bytes = bytes(OutgoingBundle.objects.get(sequence=1).data)
    later = make_fiction("Đợi lấp khoảng trống CANARY-PRIVATE")
    n_plus_2 = bundle.make_bundle([], machine="desktop", sequence=3, now=NOW, secret=SECRET)

    # Drop N+2 AFTER open_session lists names and during delivery of N: without re-reading
    # the folder after delivery, receive_own_newer misses the gap at 2 and pushes `later`.
    class DropThreeDuringDelivery(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            super().write_new(name, data)
            if name == "desktop-000001.age":
                (self.path / "desktop-000003.age").write_bytes(n_plus_2)

    monkeypatch.setattr(adapters, "sync_folder", lambda: DropThreeDuringDelivery(drive))

    result = services.sync_now(now=NOW)
    assert result.sent == 1
    assert not OutgoingBundle.objects.exists()
    assert (drive / "desktop-000001.age").read_bytes() == waiting_bytes
    problem = SyncProblem.objects.get(machine="desktop")
    assert (problem.kind, problem.sequence) == (ProblemKind.GAP, 2)
    assert SyncChange.objects.filter(entity_id=later.pk, sent_at__isnull=True).exists()


def test_edit_saved_during_backup_is_unsent_in_backup_and_sent_by_next_push(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = make_fiction("Bản đầu CANARY-PRIVATE")
    late_id: list[UUID] = []
    real_copy = adapters.database_copy

    class EditDuringBackup:
        def copy_to(self, path: Path) -> None:
            if not late_id:
                late = make_fiction("Sửa khi đang sao lưu CANARY-PRIVATE")
                late_id.append(late.pk)
            real_copy.copy_to(path)

        def is_intact(self, path: Path) -> bool:
            return real_copy.is_intact(path)

    monkeypatch.setattr(adapters, "database_copy", EditDuringBackup())

    assert services.push(now=NOW) == 1
    assert len(late_id) == 1
    first_bundle = bundle.read_bundle((drive / "desktop-000001.age").read_bytes(), secret=SECRET)
    assert {row["id"] for row in first_bundle.changes} == {str(first.pk)}

    backup_bytes = (_backup_dir(drive) / services.list_backups()[0].name).read_bytes()
    unpacked = restore_files.with_name("unpacked.sqlite3")
    unpacked.write_bytes(gzip.decompress(adapters.unseal(backup_bytes, SECRET)))
    with closing(sqlite3.connect(unpacked)) as db:
        rows = dict(db.execute("SELECT entity_id, sent_at FROM vault_syncchange").fetchall())
        assert rows[first.pk.hex] is not None
        assert rows[late_id[0].hex] is None

    assert SyncChange.objects.filter(entity_id=late_id[0], sent_at__isnull=True).exists()
    assert services.push(now=NOW + timedelta(seconds=1)) == 2
    second_bundle = bundle.read_bundle((drive / "desktop-000002.age").read_bytes(), secret=SECRET)
    assert {row["id"] for row in second_bundle.changes} == {str(late_id[0])}
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()


class _DamagedCopy:
    def copy_to(self, path: Path) -> None:
        path.write_bytes(b"not SQLite")

    def is_intact(self, path: Path) -> bool:
        return False


@pytest.mark.parametrize("fault", ["folder", "damaged"])
def test_backup_failure_falls_back_to_delivering_bundle_and_next_push_clears_problem(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    first = make_fiction("Bản ghi khi sao lưu lỗi CANARY-PRIVATE")

    class RefusingBackupFolder(adapters.BackupFolder):
        def write_new(self, name: str, data: bytes) -> None:
            raise OSError("backup folder read-only")

    with monkeypatch.context() as patch:
        if fault == "folder":
            patch.setattr(
                adapters,
                "backup_folder",
                lambda machine: RefusingBackupFolder(_backup_dir(drive), machine=machine),
            )
            expected_problem = BackupProblem.FOLDER
        else:
            patch.setattr(adapters, "database_copy", _DamagedCopy())
            expected_problem = BackupProblem.DAMAGED_COPY
        assert services.push(now=NOW) == 1

    assert _backup_names(drive) == []
    assert not OutgoingBundle.objects.exists()
    pushed = bundle.read_bundle((drive / "desktop-000001.age").read_bytes(), secret=SECRET)
    assert {row["id"] for row in pushed.changes} == {str(first.pk)}
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.backup_problem_at) == (expected_problem, NOW)

    make_fiction("Bản ghi sau khi hết lỗi CANARY-PRIVATE")
    assert services.push(now=NOW + timedelta(seconds=1)) == 2
    assert len(_backup_names(drive)) == 1
    machine.refresh_from_db()
    assert (machine.backup_problem, machine.backup_problem_at) == ("", None)


def test_unexpected_backup_error_never_logs_private_text_and_still_delivers(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first = make_fiction("Bản ghi lỗi bất ngờ CANARY-PRIVATE")

    class ExplodingCopy:
        def copy_to(self, path: Path) -> None:
            raise RuntimeError("secret details CANARY-PRIVATE")

        def is_intact(self, path: Path) -> bool:
            return True

    monkeypatch.setattr(adapters, "database_copy", ExplodingCopy())
    with caplog.at_level("ERROR", logger="sync.backup"):
        assert services.push(now=NOW) == 1

    assert "CANARY-PRIVATE" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert not OutgoingBundle.objects.exists()
    pushed = bundle.read_bundle((drive / "desktop-000001.age").read_bytes(), secret=SECRET)
    assert {row["id"] for row in pushed.changes} == {str(first.pk)}
    assert Machine.objects.get().backup_problem == BackupProblem.UNEXPECTED


def test_manual_backup_while_push_delivers_newest_restores_to_live_state(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    _save_test_db(empty_db)
    make_fiction("Truyện đồng thời CANARY-PRIVATE")
    backup_running = threading.Event()
    allow_backup_finish = threading.Event()
    push_finished = threading.Event()
    first_write = True

    class BlockingBackupFolder(adapters.BackupFolder):
        def write_new(self, name: str, data: bytes) -> None:
            nonlocal first_write
            if first_write:
                first_write = False
                backup_running.set()
                assert allow_backup_finish.wait(timeout=5)
            super().write_new(name, data)

    monkeypatch.setattr(
        adapters,
        "backup_folder",
        lambda machine: BlockingBackupFolder(_backup_dir(drive), machine=machine),
    )

    backup_errors: list[BaseException] = []
    push_errors: list[BaseException] = []
    backup_result: list[str] = []
    push_result: list[int | None] = []

    def run_backup() -> None:
        try:
            backup_result.append(services.backup_now(now=NOW))
        except BaseException as exc:
            backup_errors.append(exc)
        finally:
            _close_thread_connections()

    def run_push() -> None:
        try:
            push_result.append(services.push(now=NOW))
        except BaseException as exc:
            push_errors.append(exc)
        finally:
            push_finished.set()
            _close_thread_connections()

    t_backup = threading.Thread(target=run_backup)
    t_push = threading.Thread(target=run_push)
    t_backup.start()
    try:
        assert backup_running.wait(timeout=5)
        with pytest.raises(services.BackupError, match="Đang sao lưu"):
            services.backup_now(now=NOW)
        with pytest.raises(services.BackupError, match="Đang sao lưu"):
            services.backup_if_due(now=NOW)
        t_push.start()
        assert not push_finished.wait(timeout=0.05)
    finally:
        allow_backup_finish.set()
        t_backup.join(timeout=5)
        t_push.join(timeout=5)

    assert not backup_errors
    assert not push_errors
    assert push_result == [1]
    assert len(backup_result) == 1
    names = _backup_names(drive)
    assert len(names) == 2

    # First order: push waited behind manual backup, so push's backup is newest; restore it.
    expected_push_newest = _snapshot_state()
    newest_push = services.list_backups()[0].name
    assert newest_push != backup_result[0]
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(newest_push, now=NOW)
    _load_test_db(restore_files)
    fresh_one = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == fresh_one
    assert not OutgoingBundle.objects.exists()
    _assert_matches_after_fresh_push(expected_push_newest, fresh_seq=fresh_one, push_at=NOW)
    assert services.sync_now(now=NOW).sent is None

    # Second order: manual backup runs during bundle write, so manual backup is newest.
    make_fiction("Truyện hai CANARY-PRIVATE")
    manual_after_push_backup: list[str] = []
    expected_second = bundle.bundle_file_name("desktop", fresh_one + 1)

    class ManualDuringBundleWrite(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == expected_second:
                manual_after_push_backup.append(services.backup_now(now=NOW))
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: ManualDuringBundleWrite(drive))
        assert services.push(now=NOW) == fresh_one + 1
    assert len(manual_after_push_backup) == 1

    expected_manual_newest = _snapshot_state()
    newest_manual = services.list_backups()[0].name
    assert newest_manual == manual_after_push_backup[0]
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(newest_manual, now=NOW + timedelta(seconds=1))
    _load_test_db(restore_files)
    fresh_two = fresh_sequence(NOW + timedelta(seconds=1), known=fresh_one + 1)
    assert services.sync_now(now=NOW).sent == fresh_two
    assert not OutgoingBundle.objects.exists()
    _assert_matches_after_fresh_push(expected_manual_newest, fresh_seq=fresh_two, push_at=NOW)
    assert services.sync_now(now=NOW).sent is None


@pytest.mark.parametrize("give_up_from", [1, 2], ids=["k-less-than-n", "k-equals-n"])
def test_ask_inside_a_given_up_bundle_is_carried_by_the_replacement(
    restore_files: Path, drive: Path, give_up_from: int
) -> None:
    make_fiction("Truyện một CANARY-PRIVATE")
    assert services.push(now=NOW) == 1
    # Laptop bundle 2 is refused on apply, so desktop asks laptop from 2 in bundle 2.
    deliver(drive, [], [{}])
    services.apply_received(now=NOW)
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY
    services.ask_resend(machine="laptop", sequence=2, now=NOW)
    assert services.push(now=NOW) == 2
    assert GiveUp.objects.get(machine="laptop", before_sequence__isnull=True).asked_in == 2

    # Laptop asks desktop from K <= 2 (received even while laptop bundle 2 waits on apply).
    deliver(drive, [], asks={"desktop": give_up_from})
    assert services.push(now=NOW) == 3
    sent = bundle.read_bundle((drive / "desktop-000003.age").read_bytes(), secret=SECRET)
    assert sent.gives_up == give_up_from
    assert sent.asks == {"laptop": 2}
    assert GiveUp.objects.get(machine="laptop", before_sequence__isnull=True).asked_in == 3

    # Once laptop answers our ask, a later give-up does not carry it again.
    deliver(drive, [], gives_up=2)
    assert services.apply_received(now=NOW) == 1
    deliver(drive, [], asks={"desktop": 3})
    assert services.push(now=NOW) == 4
    fourth = bundle.read_bundle((drive / "desktop-000004.age").read_bytes(), secret=SECRET)
    assert fourth.gives_up == give_up_from
    assert fourth.asks == {}


def test_clock_four_years_ahead_for_one_backup_does_not_poison_today_timer(
    restore_files: Path, drive: Path
) -> None:
    future = NOW + timedelta(days=4 * 365)
    services.backup_now(now=future)
    ticks = iter([NOW, NOW, NOW + timedelta(minutes=15), NOW + timedelta(minutes=15)])

    class StopImmediately:
        def wait(self, timeout: float) -> bool:
            return True

    timer = SyncTimer(now=lambda: next(ticks), stop=StopImmediately())
    timer.tick()
    timer.tick()

    today_files = [name for name in _backup_names(drive) if "-20261201-" in name]
    assert len(today_files) == 1
    assert Machine.objects.get().last_backup_name == today_files[0]
    assert Machine.objects.get().last_backup_at == NOW


def test_two_pushes_in_one_second_both_exist(restore_files: Path, drive: Path) -> None:
    make_fiction("Một CANARY-PRIVATE")
    assert services.push(now=NOW) == 1
    first_name = Machine.objects.get().last_backup_name
    first_bytes = (_backup_dir(drive) / first_name).read_bytes()

    make_fiction("Hai CANARY-PRIVATE")
    assert services.push(now=NOW) == 2
    second_name = Machine.objects.get().last_backup_name

    assert second_name != first_name
    assert _backup_names(drive) == sorted([first_name, second_name])
    assert (_backup_dir(drive) / first_name).read_bytes() == first_bytes


def test_five_pushes_in_one_second_keep_the_newest_three_in_order(
    restore_files: Path, drive: Path
) -> None:
    names: list[str] = []
    for number in range(1, 6):
        make_fiction(f"Truyện {number} CANARY-PRIVATE")
        assert services.push(now=NOW) == number
        names.append(Machine.objects.get().last_backup_name)

    assert names == sorted(names)
    assert len(set(names)) == 5
    assert _backup_names(drive) == names[-3:]
    assert services.list_backups()[0].name == names[-1]


@pytest.mark.parametrize("how", ["after_restore", "race_on_waiting", "race_on_push"])
def test_damaged_bundle_n_heals_self_sends_n_plus_1_and_receives_peer_bundle(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(empty_db)
    _save_test_db(peer_db)

    story = make_fiction("Truyện sửa CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    peer_story = make_fiction("Truyện máy kia ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.push(now=NOW) == 1
    _save_test_db(restore_files)

    # Laptop syncs bundle 1; deliver synthetic laptop bundles 1..2 (2 has invalid item) and
    # advance laptop's own sequence so peer_db knows it already sent 1..2.
    _load_test_db(peer_db)
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 1
    _save_test_db(peer_db)
    _load_test_db(restore_files)

    deliver(drive, [], [{}])
    services.apply_received(now=NOW)
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.CANNOT_APPLY
    services.ask_resend(machine="laptop", sequence=2, now=NOW)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 7})
    expected_rev = Entry.objects.get(pk=story.pk).rev
    _save_test_db(restore_files)

    # Laptop hides peer_story and pushes laptop-000003.age.
    _load_test_db(peer_db)
    Machine.objects.update(sequence=2)
    vault.set_sensitivity(
        peer_story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW
    )
    assert services.push(now=NOW) == 3
    _save_test_db(peer_db)
    _load_test_db(restore_files)

    damaged_bytes = b"damaged bundle 2"

    if how == "after_restore":
        assert services.push(now=NOW) == 2
        newest = services.list_backups()[0].name
        (drive / "desktop-000002.age").write_bytes(damaged_bytes)
        _save_test_db(restore_files)

        # Laptop gets stuck on damaged desktop-000002.age.
        _load_test_db(peer_db)
        assert services.sync_now(now=NOW).applied == 0
        assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.UNREADABLE
        _save_test_db(peer_db)

        # Desktop restores newest backup (holds waiting row 2), then sync_now heals it.
        _lose_live_db(restore_files, empty_db)
        assert services.restore_backup(newest, now=NOW)
        _load_test_db(restore_files)
        assert OutgoingBundle.objects.get().sequence == 2
        result = services.sync_now(now=NOW)
    else:
        if how == "race_on_waiting":

            class RefuseTwo(adapters.SyncFolder):
                def write_new(self, name: str, data: bytes) -> None:
                    if name == "desktop-000002.age":
                        raise OSError("temporary offline")
                    super().write_new(name, data)

            with monkeypatch.context() as patch:
                patch.setattr(adapters, "sync_folder", lambda: RefuseTwo(drive))
                with pytest.raises(services.SyncFolderFailed):
                    services.push(now=NOW)
            assert OutgoingBundle.objects.get().sequence == 2

        class RaceDamagedTwo(adapters.SyncFolder):
            def write_new(self, name: str, data: bytes) -> None:
                if name == "desktop-000002.age":
                    (self.path / name).write_bytes(damaged_bytes)
                super().write_new(name, data)

        with monkeypatch.context() as patch:
            patch.setattr(adapters, "sync_folder", lambda: RaceDamagedTwo(drive))
            result = services.sync_now(now=NOW)

        if how == "race_on_push":
            assert result.sent is None
            assert not OutgoingBundle.objects.exists()
            result = services.sync_now(now=NOW)

        # Verify laptop gets stuck at damaged 2 before receiving 3.
        third = drive / "desktop-000003.age"
        third_bytes = third.read_bytes()
        third.unlink()
        _save_test_db(restore_files)
        _load_test_db(peer_db)
        assert services.sync_now(now=NOW).applied == 0
        assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.UNREADABLE
        _save_test_db(peer_db)
        third.write_bytes(third_bytes)
        _load_test_db(restore_files)

    expected_healed = fresh_sequence(NOW, known=2) if how == "after_restore" else 3
    assert result.sent == expected_healed
    assert not OutgoingBundle.objects.exists()
    assert (drive / "desktop-000002.age").read_bytes() == damaged_bytes
    # The peer's mark waits behind its refused bundle 2 and changes nothing here yet.
    assert ReceivedBundle.objects.get(machine="laptop", sequence=3).applied_at is None
    assert Entry.objects.get(pk=peer_story.pk).nsfw is False
    healed = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", expected_healed)).read_bytes(), secret=SECRET
    )
    assert healed.gives_up == 2
    assert healed.asks == {"laptop": 2}
    assert str(story.pk) in {row["id"] for row in healed.changes}

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Entry.objects.get(pk=story.pk).rev == expected_rev


@pytest.mark.parametrize("giving_up_mode", [False, True], ids=["normal-restore", "give-up-restore"])
def test_restore_k1_after_k0_restore_gave_up_two_resends_x_to_laptop(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    giving_up_mode: bool,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(empty_db)
    _save_test_db(peer_db)
    _load_test_db(peer_db)
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    _save_test_db(peer_db)
    _load_test_db(empty_db)

    story_x = make_fiction("Truyện X CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    story_y = make_fiction("Truyện Y CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    earlier = NOW - timedelta(days=1)
    assert services.sync_now(now=earlier).sent == 1
    k0 = services.list_backups()[0].name
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=earlier).applied == 1
    _save_test_db(peer_db)

    _load_test_db(restore_files)
    edited_x = update_fiction(story_x.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})

    class RefuseTwo(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000002.age":
                raise OSError("never reached Drive")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseTwo(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)
    k1 = services.list_backups()[0].name

    # Disk dies -> real restore_backup(k0) -> hide Y -> push fresh s+1 declaring gives_up=2.
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(k0, now=NOW)
    _load_test_db(restore_files)
    vault.set_sensitivity(story_y.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    fresh_one = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == fresh_one
    _save_test_db(restore_files)

    # Laptop receives s+1 and closes [2, s+1).
    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    _save_test_db(peer_db)

    # Restore k1 (holds waiting OutgoingBundle 2): drops waiting 2, keeps Y hidden, resends X.
    t2 = NOW + timedelta(seconds=5)
    restore_fn = services.restore_backup_giving_up if giving_up_mode else services.restore_backup
    assert restore_fn(k1, now=t2)
    _load_test_db(restore_files)
    assert not OutgoingBundle.objects.exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()
    fresh_two = fresh_sequence(t2, known=fresh_one)
    assert services.sync_now(now=t2).sent == fresh_two
    assert not (drive / "desktop-000002.age").exists()
    resent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_two)).read_bytes(), secret=SECRET
    )
    assert resent.gives_up == 2
    assert str(story_x.pk) in {row["id"] for row in resent.changes}
    expected_synced = _synced_snapshot()
    _save_test_db(restore_files)

    # Laptop applies fresh_two -> X reaches laptop, both machines equal, nothing open.
    _load_test_db(peer_db)
    assert services.sync_now(now=t2).applied == 1
    assert Entry.objects.get(pk=story_x.pk).rev == edited_x.rev
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


@pytest.mark.parametrize("giving_up_mode", [False, True], ids=["normal-restore", "give-up-restore"])
def test_superseded_copy_refuses_restore_in_both_modes_and_keeps_live_hide(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    giving_up_mode: bool,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    _save_test_db(empty_db)
    story_x = make_fiction("Truyện X CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    story_y = make_fiction("Truyện Y CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    earlier = NOW - timedelta(days=1)
    assert services.sync_now(now=earlier).sent == 1
    k0 = services.list_backups()[0].name

    update_fiction(story_x.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})

    class RefuseTwo(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000002.age":
                raise OSError("never reached Drive")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseTwo(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)
    k1 = services.list_backups()[0].name

    # Simulate an older copy put back manually (or before pre9-10) pushing another bundle 2.
    _unpack_backup(drive, k0, restore_files)
    _load_test_db(restore_files)
    vault.set_sensitivity(story_y.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)
    live_bytes = restore_files.read_bytes()

    restore_fn = services.restore_backup_giving_up if giving_up_mode else services.restore_backup
    with pytest.raises(services.BackupError) as exc_info:
        restore_fn(k1, now=NOW + timedelta(seconds=1))
    assert str(exc_info.value) == (
        "Bản sao lưu này được tạo trước khi máy này gửi một gói khác cùng số 2. "
        "Hãy chọn bản sao lưu mới hơn."
    )
    assert restore_files.read_bytes() == live_bytes
    _load_test_db(restore_files)
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()


@pytest.mark.parametrize("giving_up_mode", [False, True], ids=["normal-restore", "give-up-restore"])
@pytest.mark.parametrize("pv_state", ["absent", "damaged"])
def test_copy_with_waiting_n_restores_when_pv_sync_file_is_absent_or_damaged(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    giving_up_mode: bool,
    pv_state: str,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    _save_test_db(empty_db)
    story = make_fiction("Truyện chờ CANARY-PRIVATE")

    class RefuseOne(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                raise OSError("never reached Drive")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseOne(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)

    k1 = services.list_backups()[0].name
    expected_synced = _synced_snapshot()
    if pv_state == "damaged":
        (drive / "desktop-000001.age").write_bytes(b"damaged bundle 1")

    _lose_live_db(restore_files, empty_db)
    restore_fn = services.restore_backup_giving_up if giving_up_mode else services.restore_backup
    assert restore_fn(k1, now=NOW)
    _load_test_db(restore_files)
    if pv_state == "absent":
        assert not OutgoingBundle.objects.exists()
    else:
        assert OutgoingBundle.objects.get().sequence == 1

    result = services.sync_now(now=NOW)
    fresh_seq = fresh_sequence(NOW, known=1)
    assert not OutgoingBundle.objects.exists()
    assert result.sent == fresh_seq
    if pv_state == "absent":
        assert not (drive / "desktop-000001.age").exists()
    fresh = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert fresh.gives_up == 1
    assert {row["id"] for row in fresh.changes} == {str(story.pk)}

    _load_test_db(empty_db)
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 1
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


def test_replayed_own_bundle_marks_open_ask_sent(restore_files: Path, drive: Path) -> None:
    deliver(drive, [])
    (drive / bundle.bundle_file_name("laptop", 3)).write_bytes(
        bundle.make_bundle([], machine="laptop", sequence=3, now=NOW, secret=SECRET)
    )
    services.pull(now=NOW)
    services.ask_resend(machine="laptop", sequence=2, now=NOW)
    before_push = services.backup_now(now=NOW - timedelta(days=1))
    assert services.push(now=NOW) == 1
    _save_test_db(restore_files)

    assert services.restore_backup(before_push, now=NOW)
    _load_test_db(restore_files)
    assert GiveUp.objects.get(machine="laptop", before_sequence__isnull=True).asked_in == 1
    fresh_seq = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == fresh_seq
    sent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert (sent.gives_up, sent.asks, sent.changes) == (2, {}, [])
    assert services.sync_now(now=NOW).sent is None
    assert not (drive / "desktop-000002.age").exists()


def test_interleaved_process_delivery_creates_no_own_receipt(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_fiction("Gói một CANARY-PRIVATE")
    assert services.push(now=NOW) == 1
    second_bytes = bundle.make_bundle([], machine="desktop", sequence=2, now=NOW, secret=SECRET)
    injected = False

    class InterleavedFolder(adapters.SyncFolder):
        def names(self) -> list[str]:
            nonlocal injected
            result = super().names()
            if not injected:
                injected = True
                # Another process commits bundle 2 after open_session read Machine(sequence=1).
                Machine.objects.update(sequence=2)
                OutgoingBundle.objects.create(sequence=2, data=second_bytes, created_at=NOW)
            return result

    monkeypatch.setattr(adapters, "sync_folder", lambda: InterleavedFolder(drive))
    result = services.sync_now(now=NOW)
    assert result.sent == 2
    assert not OutgoingBundle.objects.exists()
    assert (drive / "desktop-000002.age").read_bytes() == second_bytes
    assert not ReceivedBundle.objects.filter(machine="desktop").exists()


@pytest.mark.parametrize("stage", ["push", "deliver_waiting"])
def test_same_bytes_in_file_exists_race_succeeds_without_error(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    make_fiction("Truyện trùng byte CANARY-PRIVATE")
    if stage == "deliver_waiting":

        class RefuseOnce(adapters.SyncFolder):
            def write_new(self, name: str, data: bytes) -> None:
                if name == "desktop-000001.age":
                    raise OSError("temporary offline")
                super().write_new(name, data)

        with monkeypatch.context() as patch:
            patch.setattr(adapters, "sync_folder", lambda: RefuseOnce(drive))
            with pytest.raises(services.SyncFolderFailed):
                services.push(now=NOW)
        expected_bytes = bytes(OutgoingBundle.objects.get(sequence=1).data)

    written: list[bytes] = []

    class SameBytesRace(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                written.append(data)
                (self.path / name).write_bytes(data)
            super().write_new(name, data)

    monkeypatch.setattr(adapters, "sync_folder", lambda: SameBytesRace(drive))
    assert services.push(now=NOW) is None
    assert not OutgoingBundle.objects.exists()
    assert len(written) == 1
    assert (drive / "desktop-000001.age").read_bytes() == written[0]
    if stage == "deliver_waiting":
        assert written[0] == expected_bytes
    assert services.sync_now(now=NOW).sent is None


def test_push_rolls_back_everything_when_outgoing_row_cannot_be_saved(
    restore_files: Path, drive: Path
) -> None:
    deliver(drive, [])
    (drive / bundle.bundle_file_name("laptop", 3)).write_bytes(
        bundle.make_bundle([], machine="laptop", sequence=3, now=NOW, secret=SECRET)
    )
    services.pull(now=NOW)
    services.ask_resend(machine="laptop", sequence=2, now=NOW)
    story = make_fiction("Truyện hoàn tác CANARY-PRIVATE")

    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TRIGGER fail_outgoing_insert "
            "BEFORE INSERT ON sync_outgoingbundle "
            "BEGIN SELECT RAISE(ABORT, 'disk full'); END;"
        )
    try:
        with pytest.raises(DatabaseError):
            services.push(now=NOW)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP TRIGGER IF EXISTS temp.fail_outgoing_insert")

    assert SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()
    assert GiveUp.objects.get(machine="laptop", before_sequence__isnull=True).asked_in is None
    machine = Machine.objects.get()
    assert (machine.sequence, machine.last_push_at) == (0, None)
    assert not OutgoingBundle.objects.exists()
    assert not (drive / "desktop-000001.age").exists()
    assert _backup_names(drive) == []


def test_waiting_bundle_delivered_with_nothing_new_makes_one_backup_and_returns_n(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_fiction("Gói chờ duy nhất CANARY-PRIVATE")
    real_copy = adapters.database_copy

    class StopBeforeBackup:
        def copy_to(self, path: Path) -> None:
            raise _ProcessKill("stopped after step 3")

        def is_intact(self, path: Path) -> bool:
            return real_copy.is_intact(path)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "database_copy", StopBeforeBackup())
        with pytest.raises(_ProcessKill):
            services.push(now=NOW)

    assert OutgoingBundle.objects.get().sequence == 1
    assert _backup_names(drive) == []

    result = services.sync_now(now=NOW)
    assert result.sent == 1
    assert len(_backup_names(drive)) == 1
    assert not OutgoingBundle.objects.exists()
    assert (drive / "desktop-000001.age").exists()
    assert services.sync_now(now=NOW).sent is None
    assert len(_backup_names(drive)) == 1


@pytest.mark.parametrize("giving_up_mode", [False, True], ids=["normal-restore", "give-up-restore"])
@pytest.mark.parametrize("pv_state", ["damaged", "absent"])
def test_restore_k1_delivers_live_waiting_fresh_bundle_and_resends_x_to_laptop(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    giving_up_mode: bool,
    pv_state: str,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(empty_db)
    _save_test_db(peer_db)
    _load_test_db(peer_db)
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    _save_test_db(peer_db)
    _load_test_db(empty_db)

    story_x = make_fiction("Truyện X CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    story_y = make_fiction("Truyện Y CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    earlier = NOW - timedelta(days=1)
    assert services.sync_now(now=earlier).sent == 1
    k0 = services.list_backups()[0].name
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=earlier).applied == 1
    _save_test_db(peer_db)

    _load_test_db(restore_files)
    fresh_one = fresh_sequence(NOW, known=1)
    fresh_one_name = bundle.bundle_file_name("desktop", fresh_one)

    class RefuseOutgoing(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name in {"desktop-000002.age", fresh_one_name}:
                raise OSError("never reached Drive")
            super().write_new(name, data)

    edited_x = update_fiction(story_x.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseOutgoing(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)
    k1 = services.list_backups()[0].name

    # Disk dies -> real restore_backup(k0) -> hide Y -> fresh push fails (live OutgoingBundle).
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(k0, now=NOW)
    _load_test_db(restore_files)
    vault.set_sensitivity(story_y.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseOutgoing(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)
    assert OutgoingBundle.objects.get().sequence == fresh_one
    if pv_state == "damaged":
        (drive / "desktop-000002.age").write_bytes(b"damaged bundle 2")
    _save_test_db(restore_files)

    # Restore k1: delivers live fresh_one to PV-Sync, replays it, drops OutgoingBundle(2),
    # keeps Y hidden, and next push resends X so both machines equal with nothing open.
    t2 = NOW + timedelta(seconds=5)
    restore_fn = services.restore_backup_giving_up if giving_up_mode else services.restore_backup
    assert restore_fn(k1, now=t2)
    _load_test_db(restore_files)
    assert not OutgoingBundle.objects.exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()
    fresh_two = fresh_sequence(t2, known=fresh_one)
    assert services.sync_now(now=t2).sent == fresh_two
    if pv_state == "absent":
        assert not (drive / "desktop-000002.age").exists()
    expected_synced = _synced_snapshot()
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=t2).applied == 2
    assert Entry.objects.get(pk=story_x.pk).rev == edited_x.rev
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


@pytest.mark.parametrize("giving_up_mode", [False, True], ids=["normal-restore", "give-up-restore"])
@pytest.mark.parametrize("pv_state", ["damaged", "absent"])
def test_restore_refuses_when_live_and_copy_hold_different_waiting_rows_with_same_n(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    giving_up_mode: bool,
    pv_state: str,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    _save_test_db(empty_db)
    story_x = make_fiction("Truyện X CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    story_y = make_fiction("Truyện Y CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW - timedelta(days=1)).sent == 1
    k0 = services.list_backups()[0].name

    class RefuseTwo(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000002.age":
                raise OSError("never reached Drive")
            super().write_new(name, data)

    update_fiction(story_x.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseTwo(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)
    k1 = services.list_backups()[0].name

    # Simulate an older copy put back manually (or before pre9-10) failing to push another 2.
    _unpack_backup(drive, k0, restore_files)
    _load_test_db(restore_files)
    vault.set_sensitivity(story_y.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseTwo(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)
    assert OutgoingBundle.objects.get().sequence == 2

    if pv_state == "damaged":
        (drive / "desktop-000002.age").write_bytes(b"damaged bundle 2")
    _save_test_db(restore_files)
    live_bytes = restore_files.read_bytes()
    pv_sync_before = {p.name: p.read_bytes() for p in drive.iterdir()}

    restore_fn = services.restore_backup_giving_up if giving_up_mode else services.restore_backup
    with pytest.raises(services.BackupError) as exc_info:
        restore_fn(k1, now=NOW + timedelta(seconds=1))
    assert str(exc_info.value) == (
        "Bản sao lưu này được tạo trước khi máy này gửi một gói khác cùng số 2. "
        "Hãy chọn bản sao lưu mới hơn."
    )
    assert restore_files.read_bytes() == live_bytes
    assert {p.name: p.read_bytes() for p in drive.iterdir()} == pv_sync_before
    _load_test_db(restore_files)
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()


@pytest.mark.parametrize("giving_up_mode", [False, True], ids=["normal-restore", "give-up-restore"])
def test_restore_accepts_when_live_and_copy_hold_same_waiting_row_with_damaged_pv_sync(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    giving_up_mode: bool,
) -> None:
    story = make_fiction("Truyện trùng hàng chờ CANARY-PRIVATE")

    class RefuseOne(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                raise OSError("never reached Drive")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseOne(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)

    k1 = services.list_backups()[0].name
    (drive / "desktop-000001.age").write_bytes(b"damaged bundle 1")
    _save_test_db(restore_files)

    restore_fn = services.restore_backup_giving_up if giving_up_mode else services.restore_backup
    assert restore_fn(k1, now=NOW)
    _load_test_db(restore_files)
    assert OutgoingBundle.objects.get().sequence == 1

    result = services.sync_now(now=NOW)
    fresh_seq = fresh_sequence(NOW, known=1)
    assert result.sent == fresh_seq
    assert not OutgoingBundle.objects.exists()
    healed = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert healed.gives_up == 1
    assert {row["id"] for row in healed.changes} == {str(story.pk)}


@pytest.mark.parametrize(
    ("three_gives_up", "carry_stale_x"),
    [(None, False), (2, False), (2, True)],
    ids=["no-give-up", "gives-up-2", "gives-up-2-stale-x"],
)
def test_damaged_n_and_newer_own_bundle_during_write_takes_in_newer_hide_next_sync(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    three_gives_up: int | None,
    carry_stale_x: bool,
) -> None:
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)

    story_x = make_fiction("Truyện X CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    story_y = make_fiction("Truyện Y CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 1
    _save_test_db(peer_db)
    _load_test_db(restore_files)

    # Prepare an older own bundle 3 that hides Y (and optionally declares gives_up=2,
    # even carrying X at its old public version).
    y_rec = record_now(ENTRY_ENTITY, story_y.pk)
    assert y_rec is not None
    y_rec["entry"]["nsfw"] = True
    hide_rev = uuid4()
    three_items = [
        item(
            ENTRY_ENTITY,
            story_y.pk,
            base=story_y.rev,
            rev=hide_rev,
            record=with_rev(y_rec, hide_rev),
        )
    ]
    if carry_stale_x:
        x_public = record_now(ENTRY_ENTITY, story_x.pk)
        assert x_public is not None
        three_items.append(
            item(ENTRY_ENTITY, story_x.pk, base=None, rev=story_x.rev, record=x_public)
        )
    own_three = bundle.make_bundle(
        three_items,
        machine="desktop",
        sequence=3,
        now=NOW,
        secret=SECRET,
        gives_up=three_gives_up,
    )

    vault.set_sensitivity(story_x.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)

    class DropDamagedTwoAndGoodThree(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000002.age":
                (self.path / "desktop-000002.age").write_bytes(b"damaged bundle 2")
                (self.path / "desktop-000003.age").write_bytes(own_three)
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: DropDamagedTwoAndGoodThree(drive))
        first = services.sync_now(now=NOW)

    assert first.sent is None
    assert not OutgoingBundle.objects.exists()
    assert not (drive / "desktop-000004.age").exists()
    _save_test_db(restore_files)

    # Laptop syncs while only damaged 2 and older 3 are in PV-Sync.
    _load_test_db(peer_db)
    after_three = services.sync_now(now=NOW)
    assert after_three.applied == (1 if three_gives_up == 2 else 0)
    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_x.pk).exists()
    _save_test_db(peer_db)

    _load_test_db(restore_files)
    second = services.sync_now(now=NOW)
    assert second.sent == 4
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_x.pk).exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()
    assert ReceivedBundle.objects.filter(
        machine="desktop", sequence=3, applied_at__isnull=False
    ).exists()
    replacement = bundle.read_bundle((drive / "desktop-000004.age").read_bytes(), secret=SECRET)
    assert replacement.gives_up is not None
    assert replacement.gives_up <= 2
    assert str(story_x.pk) in {row["id"] for row in replacement.changes}

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_x.pk).exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story_y.pk).exists()


def test_ordinary_replay_of_own_give_up_bundle_keeps_give_up_open_until_next_sync(
    restore_files: Path, drive: Path
) -> None:
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)

    story = make_fiction("Truyện gửi lại bình thường CANARY-PRIVATE")
    assert services.push(now=NOW) == 1
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 1
    _save_test_db(peer_db)

    _load_test_db(restore_files)
    edited = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 5})
    assert services.push(now=NOW) == 2
    story_two = make_fiction("Truyện sau khoảng trống CANARY-PRIVATE")
    assert services.push(now=NOW) == 3
    (drive / "desktop-000002.age").unlink()
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 0
    services.ask_resend(machine="desktop", sequence=2, now=NOW)
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(peer_db)

    _load_test_db(restore_files)
    assert services.pull(now=NOW) == 1
    assert GiveUp.objects.filter(
        machine="desktop", from_sequence=2, before_sequence__isnull=True
    ).exists()
    before_replacement = services.backup_now(now=NOW - timedelta(days=1))

    assert services.push(now=NOW) == 4
    _save_test_db(restore_files)

    assert services.restore_backup(before_replacement, now=NOW)
    _load_test_db(restore_files)
    still_open = GiveUp.objects.get(machine="desktop", before_sequence__isnull=True)
    assert still_open.from_sequence == 2

    redeclared = services.sync_now(now=NOW)
    fresh_seq = fresh_sequence(NOW, known=4)
    assert redeclared.sent == fresh_seq
    fifth = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert fifth.gives_up == 2
    assert services.sync_now(now=NOW).sent is None
    assert not (drive / "desktop-000006.age").exists()

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied >= 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Entry.objects.get(pk=story.pk).rev == edited.rev
    assert Entry.objects.filter(pk=story_two.pk).exists()
