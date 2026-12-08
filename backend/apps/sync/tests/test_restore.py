from __future__ import annotations

import gzip
import socket
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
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
from apps.sync import adapters, bundle, records, services
from apps.sync.models import Conflict, Machine, ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import (
    LAPTOP_ID,
    NOW,
    PRIVATE,
    SECRET,
    deliver,
    forget,
    item,
    record_now,
    with_rev,
)  # fmt: skip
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
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)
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

    _load_test_db(peer_db)
    services.set_machine_name("laptop")
    Machine.objects.update(machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 6
    update_fiction(unsent.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 12})
    assert services.sync_now(now=NOW).sent is not None
    _save_test_db(peer_db)
    _load_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    result = services.sync_now(now=NOW)

    assert result.sent is None
    assert (result.received, result.applied) == (0, 0)
    assert dict(Entry.objects.exclude(pk=unsent.pk).values_list("pk", "rev")) == {
        pk: rev for pk, rev in expected.items() if pk != unsent.pk
    }
    assert Entry.objects.get(pk=story.pk).rev == change.rev
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Conflict.objects.get(entity_id=story.pk).closed_how == "applied"
    assert not SyncChange.objects.filter(entity_id=unsent.pk, sent_at__isnull=True).exists()
    assert not (drive / "desktop-000006.age").exists()
    assert services.sync_now(now=NOW).received == 0
    assert list(
        ReceivedBundle.objects.filter(machine="desktop")
        .order_by("sequence")
        .values_list("sequence", flat=True)
    ) == [3, 4, 5]
    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 0
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_backup_between_two_unsent_edits_replays_the_coalesced_change(
    restore_files: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    name = services.backup_now(now=NOW)
    latest = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 4})
    # The timer's supplied timestamp can predate edits captured by the push.
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert Entry.objects.get(pk=story.pk).rev == latest.rev
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_older_own_bundle_cannot_overwrite_a_new_local_edit(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    snapshot_edit = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    snapshot = restore_files.with_name("snapshot.sqlite3")
    _save_test_db(snapshot)
    older = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    stamp = SyncChange.objects.get(entity_id=story.pk, rev=older.rev).pk.time
    written = datetime.fromtimestamp(stamp / 1000, UTC)
    assert services.sync_now(now=written).sent == 2
    _load_test_db(snapshot)
    local = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 4})
    local_change = SyncChange.objects.get(entity_id=story.pk, rev=local.rev)
    assert local_change.pk.time > stamp
    assert local_change.base_rev == snapshot_edit.rev

    result = services.sync_now(now=written + timedelta(seconds=1))

    assert result.sent is None
    assert Entry.objects.get(pk=story.pk).rev == local.rev
    local_change.refresh_from_db()
    assert local_change.sent_at is None
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert conflict.incoming_item()["rev"] == str(older.rev)


def test_restore_keeps_a_hide_that_wasnt_in_the_interrupted_push(
    restore_files: Path,
    drive: Path,
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    make_fiction("Đã vào gói CANARY-PRIVATE")
    _, snapshot = records.unsent_items()
    vault.set_sensitivity(public.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    name = services.backup_now(now=NOW)
    _write_own(drive, 2, *snapshot)
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert SyncChange.objects.filter(entity_id=public.pk, sent_at__isnull=True).exists()
    assert services.sync_now(now=NOW).sent == 3
    resend = bundle.read_bundle((drive / "desktop-000003.age").read_bytes(), secret=SECRET)
    assert [row["id"] for row in resend.changes] == [str(public.pk)]
    assert resend.changes[0]["record"]["entry"]["nsfw"]


def test_own_gap_cannot_be_hidden_by_a_push_and_a_crash_copy_is_skipped(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    assert (waiting.sent, waiting.received, waiting.applied) == (None, 1, 1)
    assert SyncProblem.objects.get().kind == ProblemKind.GAP
    assert not (drive / "desktop-000005.age").exists()
    gap.write_bytes(delayed)
    writes_in_transaction: list[bool] = []

    class ObservedPush(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000005.age":
                writes_in_transaction.append(connection.in_atomic_block)
            super().write_new(name, data)

    monkeypatch.setattr(adapters, "sync_folder", lambda: ObservedPush(drive))
    result = services.sync_now(now=NOW)
    assert writes_in_transaction == [False]
    assert (result.sent, result.received, result.applied) == (5, 2, 2)
    assert not Conflict.objects.exists()
    assert not SyncProblem.objects.exists()
    assert Entry.objects.get(pk=first.pk).rev == first.rev


def _write_own(drive: Path, sequence: int, *rows: dict[str, object]) -> None:
    data = bundle.make_bundle(rows, machine="desktop", sequence=sequence, now=NOW, secret=SECRET)
    (drive / bundle.bundle_file_name("desktop", sequence)).write_bytes(data)


def test_peer_continues_a_held_own_change_and_later_peer_bundle_applies(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    story_data, public_data = (
        record_now(ENTRY_ENTITY, story.pk),
        record_now(ENTRY_ENTITY, public.pk),
    )
    assert story_data is not None
    assert public_data is not None
    own_rev, peer_rev, private_rev = uuid4(), uuid4(), uuid4()
    prereq = uuid4()
    _write_own(drive, 2, item(ENTRY_ENTITY, story.pk, base=prereq, rev=own_rev,
                            record=with_rev(story_data, own_rev)))  # fmt: skip
    public_data["entry"]["nsfw"] = True
    deliver(drive, [
        item(ENTRY_ENTITY, story.pk, base=own_rev, rev=peer_rev,
             record=with_rev(story_data, peer_rev)),
    ])  # fmt: skip
    deliver(drive, [
        item(ENTRY_ENTITY, story.pk, base=story.rev, rev=prereq,
             record=with_rev(story_data, prereq)),
        item(ENTRY_ENTITY, public.pk, base=public.rev, rev=private_rev,
             record=with_rev(public_data, private_rev)),
    ])  # fmt: skip

    services.sync_now(now=NOW)

    assert Entry.objects.get(pk=public.pk).nsfw
    assert ReceivedBundle.objects.filter(machine="laptop", applied_at__isnull=False).count() == 2
    assert not SyncProblem.objects.filter(machine="laptop").exists()
    assert Entry.objects.get(pk=story.pk).rev == peer_rev
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()


@pytest.mark.parametrize("file_disappears", [False, True])
def test_a_peer_cant_unhide_a_record_while_an_already_seen_hide_is_waiting(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_disappears: bool,
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    public_data = record_now(ENTRY_ENTITY, public.pk)
    assert public_data is not None
    public_rev, private_rev = uuid4(), uuid4()
    early = item(ENTRY_ENTITY, public.pk, base=public.rev, rev=public_rev,
                 record=with_rev(public_data, public_rev))  # fmt: skip
    deliver(drive, [early])
    public_data["entry"]["nsfw"] = True
    deliver(drive, [item(ENTRY_ENTITY, public.pk, base=public_rev, rev=private_rev,
                         record=with_rev(public_data, private_rev))])  # fmt: skip
    first = drive / "laptop-000001.age"
    first_data = first.read_bytes()
    first.unlink()
    assert services.sync_now(now=NOW).applied == 0
    assert Entry.objects.get(pk=public.pk).nsfw
    assert SyncProblem.objects.filter(machine="laptop", sequence=1).exists()
    first.write_bytes(first_data)
    pending = drive / "laptop-000002.age"
    sealed = pending.read_bytes()
    if file_disappears:
        pending.unlink()

    visibility_at_first_bundle_commit: list[bool] = []

    class ObservedFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            if name == "laptop-000002.age" and connection.in_atomic_block:
                assert visibility_at_first_bundle_commit == [True]
            if name == "laptop-000001.age" and connection.in_atomic_block:
                transaction.on_commit(
                    lambda: visibility_at_first_bundle_commit.append(
                        Entry.objects.get(pk=public.pk).nsfw
                    )
                )
            return super().read(name)

    monkeypatch.setattr(adapters, "sync_folder", lambda: ObservedFolder(drive))
    assert services.sync_now(now=NOW).applied == (1 if file_disappears else 2)
    assert visibility_at_first_bundle_commit == [True]
    if file_disappears:
        pending.write_bytes(sealed)
        assert services.sync_now(now=NOW).applied == 1


@pytest.mark.parametrize("broken", [False, True])
def test_forced_restore_gives_up_a_gap_applies_the_later_hide_and_pushes(
    restore_files: Path,
    drive: Path,
    broken: bool,
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    covered = make_fiction("Có trong bản sao CANARY-PRIVATE")
    name = services.backup_now(now=NOW)
    skipped = make_fiction("Bị bỏ qua CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 2
    vault.set_sensitivity(public.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)
    path = drive / "desktop-000002.age"
    sealed = path.read_bytes()
    if broken:
        path.write_bytes(b"unreadable bundle")
    else:
        path.unlink()
    warnings: list[str] = []
    assert services.restore_backup(name, now=NOW, allow_incomplete=True, warn=warnings.append)
    _load_test_db(restore_files)

    assert Entry.objects.get(pk=public.pk).nsfw
    assert not Entry.objects.filter(pk=skipped.pk).exists()
    assert not SyncChange.objects.filter(entity_id=covered.pk, sent_at__isnull=True).exists()
    assert len(warnings) == 1
    assert "000002" in warnings[0]
    assert "mất" in warnings[0]
    successor = bundle.read_bundle((drive / "desktop-000004.age").read_bytes(), secret=SECRET)
    assert successor.changes == []
    path.write_bytes(sealed)
    assert services.sync_now(now=NOW).received == 0
    assert not Entry.objects.filter(pk=skipped.pk).exists()


def test_forced_restore_keeps_an_own_pending_revision_when_the_peer_diverges(
    restore_files: Path,
    drive: Path,
) -> None:
    make_fiction("Có sẵn CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    story = make_fiction("Bản đã gửi CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 2
    shared = record_now(ENTRY_ENTITY, story.pk)
    assert shared is not None
    private = vault.set_sensitivity(
        story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW
    )
    assert services.sync_now(now=NOW).sent == 3
    peer = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=peer,
                         record=with_rev(shared, peer))])  # fmt: skip
    _save_test_db(restore_files)
    (drive / "desktop-000002.age").unlink()

    assert services.restore_backup(name, now=NOW, allow_incomplete=True)
    _load_test_db(restore_files)

    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.incoming_item()["rev"] == str(private.rev)
    assert ReceivedBundle.objects.get(machine="laptop", sequence=1).applied_at is None
    assert SyncProblem.objects.filter(machine="laptop", sequence=1).exists()


def test_peer_edit_waiting_on_a_missing_own_bundle_retries_at_exact_base(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    data = record_now(ENTRY_ENTITY, story.pk)
    assert data is not None
    own_rev, peer_rev = uuid4(), uuid4()
    _write_own(drive, 3, item(ENTRY_ENTITY, story.pk, base=story.rev, rev=own_rev,
                            record=with_rev(data, own_rev)))  # fmt: skip
    data["entry"]["nsfw"] = True
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=own_rev, rev=peer_rev,
                         record=with_rev(data, peer_rev))])  # fmt: skip

    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.get(pk=story.pk).nsfw
    _write_own(drive, 2)
    assert services.sync_now(now=NOW).applied == 2

    assert Entry.objects.get(pk=story.pk).rev == peer_rev
    assert Conflict.objects.get(entity_id=story.pk).closed_how == "applied"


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

    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_peer_commit_does_not_expose_a_pending_private_replay(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(restore_files)
    local = record_now(ENTRY_ENTITY, story.pk)
    assert local is not None
    laptop_rev = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=laptop_rev,
                         record=with_rev(local, laptop_rev))])  # fmt: skip
    assert services.apply_received(now=NOW) == 1
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    # The app may still replay after a forced offline restore with missing files.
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
