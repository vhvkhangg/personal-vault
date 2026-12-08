from __future__ import annotations

import gzip
import socket
import sqlite3
from contextlib import closing
from datetime import timedelta
from io import StringIO
from pathlib import Path
from uuid import uuid4

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import call_command
from django.db import connection, transaction
from pytest_django.fixtures import Settings

from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, services
from apps.sync.models import Conflict, ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET, deliver, forget, item, record_now, with_rev
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange
from shared.privacy import Sensitivity

pytestmark = pytest.mark.django_db(transaction=True)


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
        connection.connection.backup(out)


def _load_test_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as restored:
        restored.backup(connection.connection)


def test_restore_lists_moves_aside_and_clears_sessions(restore_files: Path) -> None:
    original = make_fiction("Truyện CANARY-PRIVATE")
    SessionStore().create()
    name = services.backup_now(now=NOW)
    assert services.backup_now(now=NOW + timedelta(days=1)) != name
    listing = StringIO()
    call_command("restore_backup", "--list", stdout=listing)
    lines = listing.getvalue().splitlines()
    assert len(lines) == 2
    assert all("byte" in line for line in lines)
    assert "2026-12-02" in lines[0]
    assert "2026-12-01" in lines[1]
    assert name in lines[1]
    assert "CANARY-PRIVATE" not in listing.getvalue()
    late = make_fiction("Bản sửa CANARY-PRIVATE")
    _save_test_db(restore_files)
    for suffix in ("-wal", "-shm"):
        restore_files.with_name(restore_files.name + suffix).write_bytes(suffix.encode())
    before = {p.name: p.read_bytes() for p in restore_files.parent.iterdir()}

    services.restore_backup(name, now=NOW)

    kept = "vault.sqlite3.before-restore-20261201-160000"
    for filename, data in before.items():
        assert (restore_files.parent / filename.replace("vault.sqlite3", kept)).read_bytes() == data
    assert {p.name for p in restore_files.parent.iterdir()} == {
        "vault.sqlite3",
        kept,
        kept + "-wal",
        kept + "-shm",
    }
    with closing(sqlite3.connect(restore_files)) as db:
        assert db.execute("SELECT id FROM vault_entry").fetchall() == [(original.pk.hex,)]
        assert db.execute("SELECT count(*) FROM django_session").fetchone() == (0,)
    with closing(sqlite3.connect(restore_files.with_name(kept))) as db:
        assert (late.pk.hex,) in db.execute("SELECT id FROM vault_entry").fetchall()


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        ("running", "đang chạy"),
        ("foreign", "máy này"),
        ("wrong-key", "passphrase"),
        ("bad-gzip", "hỏng"),
        ("bad-sqlite", "toàn vẹn"),
        ("other-id", "không thuộc máy này"),
        ("other-id-no-marker", "định danh"),
        ("newer", "mới hơn"),
    ],
)
def test_refused_restore_leaves_every_file_untouched(
    reason: str, message: str, restore_files: Path, drive: Path, settings: Settings, tmp_path: Path
) -> None:
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    folder = drive.parent / "PV-Backup"
    path = folder / name
    if reason == "foreign":
        path = path.rename(folder / name.replace("desktop", "laptop"))
    if reason == "wrong-key":
        path.write_bytes(adapters.seal(b"sealed", "a different synthetic passphrase"))
    if reason == "bad-gzip":
        path.write_bytes(adapters.seal(b"not gzip", SECRET))
    if reason == "bad-sqlite":
        path.write_bytes(adapters.seal(gzip.compress(b"not SQLite"), SECRET))
    if reason in {"newer", "other-id", "other-id-no-marker"}:
        newer = tmp_path / "newer.sqlite3"
        newer.write_bytes(gzip.decompress(adapters.unseal(path.read_bytes(), SECRET)))
        with closing(sqlite3.connect(newer)) as db, db:
            if reason == "newer":
                db.execute(
                    "INSERT INTO django_migrations(app, name, applied) VALUES (?, ?, ?)",
                    ("sync", "9999_future", NOW.isoformat()),
                )
            else:
                db.execute("UPDATE sync_machine SET machine_id = ?", [uuid4().hex])
        path.write_bytes(adapters.seal(gzip.compress(newer.read_bytes()), SECRET))
        if reason == "other-id-no-marker":
            (drive / "desktop.machine.age").unlink()
    before = {p: p.read_bytes() for p in [*restore_files.parent.iterdir(), *folder.iterdir()]}
    with socket.socket() as listener:
        if reason == "running":
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            settings.APP_PORT = listener.getsockname()[1]
        with pytest.raises(services.BackupError, match=message):
            services.restore_backup(path.name, now=NOW)
    paths = [*restore_files.parent.iterdir(), *folder.iterdir()]
    assert {p: p.read_bytes() for p in paths} == before


def test_restore_command_requires_yes_and_accepts_an_explicit_flag(
    restore_files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Bản sửa CANARY-PRIVATE")
    _save_test_db(restore_files)
    current = restore_files.read_bytes()
    output = StringIO()
    monkeypatch.setattr("builtins.input", lambda: "no")
    call_command("restore_backup", name, stdout=output)
    assert "2026-12-01" in output.getvalue()
    assert restore_files.read_bytes() == current
    call_command("restore_backup", name, "--yes", stdout=output)
    assert restore_files.read_bytes() != current


def test_refusal_reads_the_machine_name_from_wal_without_touching_live_files(
    restore_files: Path,
) -> None:
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    with closing(sqlite3.connect(restore_files)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("UPDATE sync_machine SET name = ?", ["renamed"])
        db.commit()
        before = {p.name: p.read_bytes() for p in restore_files.parent.iterdir()}
        assert restore_files.name + "-wal" in before
        with pytest.raises(services.BackupError, match="không thuộc máy này"):
            services.restore_backup(name, now=NOW)
        assert {p.name: p.read_bytes() for p in restore_files.parent.iterdir()} == before


@pytest.mark.parametrize("replacement", [False, True])
def test_restore_confirms_identity_from_the_drive_marker_or_its_own_database(
    replacement: bool,
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW)
    machine = services.set_machine_name("desktop")
    _save_test_db(restore_files)
    if replacement:
        with closing(sqlite3.connect(restore_files)) as db, db:
            db.execute("UPDATE sync_machine SET machine_id = ?", [uuid4().hex])
    else:
        (drive / "desktop.machine.age").unlink()

    assert services.restore_backup(name, now=NOW)

    with closing(sqlite3.connect(restore_files)) as db:
        assert db.execute("SELECT machine_id FROM sync_machine").fetchone() == (
            machine.machine_id.hex,
        )


def test_after_restore_own_history_catches_up_with_the_other_machine(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    make_fiction("Bản thứ hai CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 2
    unsent = make_fiction("Chưa gửi CANARY-PRIVATE")
    name = services.backup_now(now=NOW)
    assert services.sync_now(now=NOW).sent == 3

    local = record_now(ENTRY_ENTITY, story.pk)
    assert local is not None
    laptop_rev = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=laptop_rev,
                         record=with_rev(local, laptop_rev))])  # fmt: skip
    assert services.apply_received(now=NOW) == 1
    change = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 9})
    assert services.sync_now(now=NOW).sent == 4
    make_fiction("Bản thứ năm CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 5
    expected = dict(Entry.objects.values_list("pk", "rev"))
    _save_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    result = services.sync_now(now=NOW)

    assert result.sent == 6
    assert (result.received, result.applied) == (4, 4)
    assert dict(Entry.objects.values_list("pk", "rev")) == expected
    assert Entry.objects.get(pk=story.pk).rev == change.rev
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Conflict.objects.get(entity_id=story.pk).closed_how == "applied"
    assert set(
        SyncChange.objects.filter(entity_id=unsent.pk).values_list("sent_at", flat=True)
    ) == {NOW}
    resent = bundle.read_bundle((drive / "desktop-000006.age").read_bytes(), secret=SECRET)
    assert [row["id"] for row in resent.changes] == [str(unsent.pk)]
    assert services.sync_now(now=NOW).received == 0
    assert list(
        ReceivedBundle.objects.filter(machine="desktop")
        .order_by("sequence")
        .values_list("sequence", flat=True)
    ) == [3, 4, 5]


def test_own_gap_cannot_be_hidden_by_a_push_and_a_crash_copy_is_skipped(
    restore_files: Path,
    drive: Path,
) -> None:
    first = make_fiction("Đã ghi CANARY-PRIVATE")
    services.sync_now(now=NOW)
    original = (drive / "desktop-000001.age").read_bytes()
    opened = bundle.read_bundle(original, secret=SECRET)
    # A leftover file for a change already in the database, delivered out of order.
    for number in (2, 3, 4):
        data = bundle.make_bundle(
            opened.changes, machine="desktop", sequence=number, now=NOW, secret=SECRET
        )
        (drive / bundle.bundle_file_name("desktop", number)).write_bytes(data)
    gap = drive / "desktop-000003.age"
    delayed = gap.read_bytes()
    gap.unlink()
    make_fiction("Đang chờ CANARY-PRIVATE")

    waiting = services.sync_now(now=NOW)
    assert (waiting.sent, waiting.received, waiting.applied) == (None, 1, 0)
    assert SyncProblem.objects.get().kind == ProblemKind.GAP
    assert not (drive / "desktop-000005.age").exists()
    gap.write_bytes(delayed)
    result = services.sync_now(now=NOW)
    assert (result.sent, result.received, result.applied) == (5, 2, 3)
    assert not Conflict.objects.exists()
    assert not SyncProblem.objects.exists()
    assert Entry.objects.get(pk=first.pk).rev == first.rev


def test_interleaved_own_and_peer_revisions_survive_a_restore(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)

    for chapters in (2, 4):
        story.refresh_from_db()
        local = record_now(ENTRY_ENTITY, story.pk)
        assert local is not None
        laptop_rev = uuid4()
        deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=laptop_rev,
                             record=with_rev(local, laptop_rev))])  # fmt: skip
        assert services.apply_received(now=NOW) == 1
        story = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": chapters})
        assert services.sync_now(now=NOW).sent == chapters // 2 + 1
    _save_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == 4

    assert Entry.objects.get(pk=story.pk).rev == story.rev
    assert not ReceivedBundle.objects.filter(applied_at__isnull=True).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_a_locked_sidecar_rolls_back_an_earlier_move(
    restore_files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    shm = restore_files.with_name(restore_files.name + "-shm")
    shm.write_bytes(b"a locked sidecar")
    before = {p.name: p.read_bytes() for p in restore_files.parent.iterdir()}
    rename = Path.rename

    def refuse_locked(path: Path, destination: Path) -> Path:
        if path == shm:
            raise PermissionError("file open")
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", refuse_locked)
    with pytest.raises(services.BackupError, match="file đang mở"):
        services.restore_backup(name, now=NOW)

    assert {p.name: p.read_bytes() for p in restore_files.parent.iterdir()} == before


def test_replayed_edit_waits_for_a_record_created_by_the_peer(
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW)
    story = make_fiction("Truyện CANARY-PRIVATE")
    peer_copy = record_now(ENTRY_ENTITY, story.pk)
    assert peer_copy is not None
    forget(story.pk)
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=peer_copy)])
    assert services.apply_received(now=NOW) == 1
    latest = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == 2

    assert Entry.objects.get(pk=story.pk).rev == latest.rev
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_replayed_purge_waits_for_a_record_created_by_the_peer(
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW)
    story = make_fiction("Truyện CANARY-PRIVATE")
    peer_copy = record_now(ENTRY_ENTITY, story.pk)
    assert peer_copy is not None
    forget(story.pk)
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=peer_copy)])
    assert services.apply_received(now=NOW) == 1
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == 2

    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_peer_commit_does_not_expose_a_pending_private_replay(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    local = record_now(ENTRY_ENTITY, story.pk)
    assert local is not None
    laptop_rev = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=laptop_rev,
                         record=with_rev(local, laptop_rev))])  # fmt: skip
    assert services.apply_received(now=NOW) == 1
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)
    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert not Entry.objects.get(pk=story.pk).nsfw

    visibility_at_peer_commit: list[bool] = []

    class ObservedFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            if name == "laptop-000001.age" and connection.in_atomic_block:
                transaction.on_commit(
                    lambda: visibility_at_peer_commit.append(Entry.objects.get(pk=story.pk).nsfw)
                )
            return super().read(name)

    monkeypatch.setattr(adapters, "sync_folder", lambda: ObservedFolder(drive))
    assert services.sync_now(now=NOW).applied == 2
    assert visibility_at_peer_commit == [True]
