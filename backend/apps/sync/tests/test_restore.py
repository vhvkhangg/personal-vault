from __future__ import annotations

import gzip
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connection, connections
from pytest_django.fixtures import Settings

from apps.fiction.selectors import list_fiction
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import make_fiction
from apps.media import services as media_services
from apps.media.models import Media
from apps.media.tests.factories import picture_bytes, private_picture, upload
from apps.sync import adapters, bundle, records, selectors, services
from apps.sync.models import (
    AppliedChange,
    Conflict,
    GiveUp,
    Machine,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
)
from apps.sync.tests.damage import (
    execute,
    held_by_another_program,
    held_without_sharing,
    overwrite_pages,
    writes_lost,
)
from apps.sync.tests.fakes import FakeKeys, key_at
from apps.sync.tests.laptop import (
    LAPTOP_ID,
    NOW,
    PRIVATE,
    SECRET,
    TwoMachines,
    deliver,
    forget,
    fresh_sequence,
    item,
    record_now,
    with_rev,
)  # fmt: skip
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange, Tag
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db(transaction=True)
FRESH_NOW = fresh_sequence(NOW)


@pytest.fixture
def restore_files(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "app.lock").touch()  # as wherever the app ran once
    settings.DATA_DIR = data_dir
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return data_dir / "vault.sqlite3"


def _save_test_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as out:
        connection.ensure_connection()
        connection.connection.backup(out)


def _load_test_db(path: Path) -> None:
    """Go on with another copy of the database. A test that then plays the laptop names the
    row directly: the service never renames a machine its folder already knows."""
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
        "app.lock",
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
        ("wrong-key", "chìa khóa"),
        ("bad-gzip", "hỏng"),
        ("bad-sqlite", "toàn vẹn"),
        ("other-id", "không thuộc máy này"),
        ("other-id-no-marker", "định danh"),
        ("newer", "mới hơn"),
        ("newer-with-a-new-app", "mới hơn"),
    ],
)
def test_refused_restore_leaves_every_file_untouched(
    reason: str, message: str, restore_files: Path, drive: Path, tmp_path: Path
) -> None:
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    folder = drive.parent / "PV-Backup"
    path = folder / name
    if reason == "foreign":
        path = path.rename(folder / name.replace("desktop", "laptop"))
    if reason == "wrong-key":
        path.write_bytes(adapters.seal(adapters.unseal(path.read_bytes(), SECRET), key_at(5)))
    if reason == "bad-gzip":
        path.write_bytes(adapters.seal(b"not gzip", SECRET))
    if reason == "bad-sqlite":
        path.write_bytes(adapters.seal(gzip.compress(b"not SQLite"), SECRET))
    if reason.startswith(("newer", "other-id")):
        newer = tmp_path / "newer.sqlite3"
        newer.write_bytes(gzip.decompress(adapters.unseal(path.read_bytes(), SECRET)))
        with closing(sqlite3.connect(newer)) as db, db:
            if reason.startswith("newer"):
                app_label = "sync" if reason == "newer" else "an_app_of_tomorrow"
                db.execute(
                    "INSERT INTO django_migrations(app, name, applied) VALUES (?, ?, ?)",
                    (app_label, "9999_future", NOW.isoformat()),
                )
            else:
                db.execute("UPDATE sync_machine SET machine_id = ?", [uuid4().hex])
        path.write_bytes(adapters.seal(gzip.compress(newer.read_bytes()), SECRET))
        if reason == "other-id-no-marker":
            (drive / "desktop.machine.age").unlink()
    before = {p: p.read_bytes() for p in [*restore_files.parent.iterdir(), *folder.iterdir()]}
    app = held_by_another_program(restore_files.parent) if reason == "running" else nullcontext()
    with app, pytest.raises(services.BackupError, match=message):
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
    earlier = NOW - timedelta(days=1)
    assert services.sync_now(now=earlier).sent == 1
    make_fiction("Bản thứ hai CANARY-PRIVATE")
    assert services.sync_now(now=earlier).sent == 2
    unsent = make_fiction("Chưa gửi CANARY-PRIVATE")
    name = services.backup_now(now=earlier)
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
    # The laptop goes on: its identity file is already in the folder, so no naming here.
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 6
    update_fiction(unsent.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 12})
    assert services.sync_now(now=NOW).sent is not None
    _save_test_db(peer_db)
    _load_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    result = services.sync_now(now=NOW)

    assert result.sent == FRESH_NOW
    assert (result.received, result.applied) == (0, 0)
    fresh_bundle = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", FRESH_NOW)).read_bytes(), secret=SECRET
    )
    assert (fresh_bundle.gives_up, fresh_bundle.changes) == (6, [])
    assert dict(Entry.objects.exclude(pk=unsent.pk).values_list("pk", "rev")) == {
        pk: rev for pk, rev in expected.items() if pk != unsent.pk
    }
    assert Entry.objects.get(pk=story.pk).rev == change.rev
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Conflict.objects.get(entity_id=story.pk).closed_how == "applied"
    assert not SyncChange.objects.filter(entity_id=unsent.pk, sent_at__isnull=True).exists()
    assert not (drive / "desktop-000006.age").exists()
    later = services.sync_now(now=NOW)
    assert (later.sent, later.received) == (None, 0)
    assert list(
        ReceivedBundle.objects.filter(machine="desktop")
        .order_by("sequence")
        .values_list("sequence", flat=True)
    ) == [3, 4, 5]
    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_restore_replays_two_keep_here_resolutions_on_one_record(
    restore_files: Path, drive: Path
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    other = make_fiction("Bản khác CANARY-PRIVATE")
    earlier = NOW - timedelta(days=1)
    assert services.sync_now(now=earlier).sent == 1
    name = services.backup_now(now=earlier)
    shared = record_now(ENTRY_ENTITY, story.pk)
    assert shared is not None

    local = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    assert services.sync_now(now=NOW).sent == 2
    first_local = local.rev
    peer_base = story.rev
    for sequence in (3, 4):
        peer_rev = uuid4()
        deliver(drive, [item(ENTRY_ENTITY, story.pk, base=peer_base, rev=peer_rev,
                             record=with_rev(shared, peer_rev))])  # fmt: skip
        assert services.sync_now(now=NOW).applied == 1
        conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
        if sequence == 4:
            vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
            local.refresh_from_db()
        services.keep_here(
            conflict.pk, mode=PRIVATE, seen=services.Seen(local.rev, peer_rev), now=NOW
        )
        local.refresh_from_db()
        assert services.sync_now(now=NOW).sent == sequence
        peer_base = peer_rev
    newest_local = local.rev
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.machine == "desktop"
    assert held.incoming_item()["rev"] == str(newest_local)
    assert held.incoming_item()["record"]["entry"]["rating"] == 4
    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.rating) == (first_local, None)
    assert not ReceivedBundle.objects.filter(applied_at__isnull=True).exists()
    assert not SyncProblem.objects.filter(kind=ProblemKind.CANNOT_APPLY).exists()

    other_data = record_now(ENTRY_ENTITY, other.pk)
    assert other_data is not None
    later_rev = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, other.pk, base=other.rev, rev=later_rev,
                         record=with_rev(other_data, later_rev))])  # fmt: skip
    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.get(pk=other.pk).rev == later_rev


@pytest.mark.parametrize("flags", [(), ("--give-up",)])
def test_restore_waits_when_an_own_bundle_would_replace_a_peer_conflict(
    restore_files: Path, drive: Path, flags: tuple[str, ...]
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    shared = record_now(ENTRY_ENTITY, story.pk)
    assert shared is not None
    local = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    assert services.sync_now(now=NOW).sent == 2

    peer_rev = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=peer_rev,
                         record=with_rev(shared, peer_rev))])  # fmt: skip
    assert services.sync_now(now=NOW).applied == 1
    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.machine == "laptop"
    assert held.incoming_item()["rev"] == str(peer_rev)
    name = services.backup_now(now=NOW)

    # The laptop resolves the conflict on top of the revision it saw here.
    resolution = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=local.rev, rev=resolution,
                         record=with_rev(shared, resolution))])  # fmt: skip
    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.get(pk=story.pk).rev == resolution
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()
    latest = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)

    path = drive / bundle.bundle_file_name("laptop", 2)
    sealed = path.read_bytes()
    path.unlink()
    with pytest.raises(CommandError) as refused:
        call_command("restore_backup", name, "--yes", *flags, stdout=StringIO())
    assert str(refused.value) == (
        "Thiếu hoặc chưa xử lý được gói đồng bộ của máy này: 000003. Đợi hoặc khôi phục file của "
        "máy kia trên Google Drive, hoặc chọn bản sao lưu mới hơn."
    )

    path.write_bytes(sealed)
    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert Entry.objects.get(pk=story.pk).rev == latest.rev


@pytest.mark.parametrize("fault", ["missing", "unreadable"])
@pytest.mark.parametrize("peer_has_tail", [True, False], ids=["applied-tail", "missed-tail"])
def test_own_give_up_recovers_only_the_tail_the_peer_applied(
    restore_files: Path, drive: Path, fault: str, peer_has_tail: bool
) -> None:
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)
    hidden = make_fiction("CANARY-PRIVATE later hide")
    already = make_fiction("CANARY-PRIVATE already hidden", nsfw=True)
    edited = make_fiction("CANARY-PRIVATE later edit")
    name = services.backup_now(now=NOW - timedelta(days=1))
    assert services.sync_now(now=NOW).sent == 1
    early = make_fiction("CANARY-PRIVATE recovered from two")
    assert services.sync_now(now=NOW).sent == 2
    prefix = make_fiction("CANARY-PRIVATE recovered from three")
    vault.set_rating(hidden.pk, mode=PRIVATE, rating=2, now=NOW)
    prefix_rev = Entry.objects.get(pk=hidden.pk).rev
    assert services.sync_now(now=NOW).sent == 3
    vault.set_nsfw(already.pk, mode=PRIVATE, nsfw=False, now=NOW)
    vault.set_rating(edited.pk, mode=PRIVATE, rating=4, now=NOW)
    assert services.sync_now(now=NOW).sent == 4
    fourth_rev = Entry.objects.get(pk=edited.pk).rev
    vault.set_nsfw(already.pk, mode=PRIVATE, nsfw=True, now=NOW)
    vault.set_nsfw(hidden.pk, mode=PRIVATE, nsfw=True, now=NOW)
    vault.set_rating(edited.pk, mode=PRIVATE, rating=5, now=NOW)
    assert services.sync_now(now=NOW).sent == 5
    tail_revs = dict(Entry.objects.values_list("pk", "rev"))
    _save_test_db(restore_files)

    lost = drive / "desktop-000004.age"
    sealed = lost.read_bytes()
    _load_test_db(peer_db)
    Machine.objects.update(name="laptop")
    if not peer_has_tail:
        lost.unlink()
    assert services.sync_now(now=NOW).applied == (5 if peer_has_tail else 3)
    _save_test_db(peer_db)
    if fault == "unreadable":
        lost.write_bytes(b"damaged synthetic bundle")
    else:
        lost.unlink(missing_ok=True)
    _load_test_db(restore_files)

    with pytest.raises(CommandError, match=r"máy này: 000004\..*--give-up"):
        call_command("restore_backup", name, "--yes", stdout=StringIO())
    output = StringIO()
    call_command("restore_backup", name, "--give-up", "--yes", stdout=output)
    assert "Bỏ hẳn các gói từ 000004 trở đi của máy này" in output.getvalue()
    assert "sẽ mất" in output.getvalue()
    _load_test_db(restore_files)

    receipts = ReceivedBundle.objects.filter(machine="desktop").order_by("sequence")
    assert list(receipts.values_list("sequence", flat=True)) == [1, 2, 3, 5]
    given_up = receipts.filter(given_up_at__isnull=False)
    assert list(given_up.values_list("sequence", flat=True)) == [5]
    for row in given_up:
        assert row.received_at == row.applied_at == row.given_up_at
    assert not receipts.filter(applied_at__isnull=True).exists()
    declaration = GiveUp.objects.get(machine="desktop")
    assert (declaration.from_sequence, declaration.asked_at) == (4, None)
    assert not selectors.machine_status(mode=PRIVATE).problems
    assert Entry.objects.get(pk=early.pk).rev == early.rev
    assert Entry.objects.get(pk=prefix.pk).rev == prefix.rev
    assert Entry.objects.get(pk=edited.pk).rev == edited.rev
    assert Entry.objects.get(pk=already.pk).rev == already.rev
    here = Entry.objects.get(pk=hidden.pk)
    assert (here.rev, here.rating, here.nsfw) == (prefix_rev, 2, False)
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    _save_test_db(restore_files)

    fresh_seq = Machine.objects.get().fresh_from + 1
    assert fresh_seq > 5
    assert services.sync_now(now=NOW).sent == fresh_seq
    announced = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq)).read_bytes(), secret=SECRET
    )
    assert (announced.gives_up, announced.changes) == (4, [])
    lost.write_bytes(sealed)
    assert services.sync_now(now=NOW).applied == 0
    assert Entry.objects.get(pk=edited.pk).rev == edited.rev
    _save_test_db(restore_files)
    lost.unlink()

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    if peer_has_tail:
        assert services.sync_now(now=NOW).sent == 1
        reply = bundle.read_bundle((drive / "laptop-000001.age").read_bytes(), secret=SECRET)
        returned = {row["id"]: row for row in reply.changes}
        assert set(returned) == set(map(str, (edited.pk, hidden.pk, already.pk)))
        assert all(row["base_rev"] is None for row in returned.values())
        returned_edit = returned[str(edited.pk)]
        history = {
            rev
            for revisions in AppliedChange.objects.filter(entity_id=edited.pk).values_list(
                "revs", flat=True
            )
            for rev in revisions
        }
        assert {str(edited.rev), str(fourth_rev), str(tail_revs[edited.pk])} <= history
        assert set(returned_edit["earlier_revs"]) == history - {returned_edit["rev"]}
    else:
        # The peer saw bundle 5 past the gap but never applied it: it has nothing to send back.
        assert services.sync_now(now=NOW).sent is None
        reply_range = GiveUp.objects.get(machine="desktop")
        assert (reply_range.from_sequence, reply_range.before_sequence, reply_range.resent_in) == (
            4, fresh_seq, None,
        )  # fmt: skip

    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == int(peer_has_tail)
    before_tail = {edited.pk: edited.rev, hidden.pk: prefix_rev, already.pk: already.rev}
    expected = {pk: tail_revs[pk] for pk in before_tail} if peer_has_tail else before_tail
    assert dict(Entry.objects.filter(pk__in=before_tail).values_list("pk", "rev")) == expected
    assert Entry.objects.get(pk=hidden.pk).nsfw is peer_has_tail
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_losing_a_restore_declaration_still_recovers_the_applied_tail(
    restore_files: Path, drive: Path
) -> None:
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)
    story = make_fiction("Story before the backup")
    name = services.backup_now(now=NOW - timedelta(days=1))
    assert services.sync_now(now=NOW).sent == 1
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    tail_rev = Entry.objects.get(pk=story.pk).rev
    assert services.sync_now(now=NOW).sent == 2
    later = make_fiction("Story created in the lost tail")
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    Machine.objects.update(name="laptop")
    assert services.sync_now(now=NOW).applied == 3
    _save_test_db(peer_db)
    (drive / "desktop-000002.age").unlink()
    _load_test_db(restore_files)

    call_command("restore_backup", name, "--give-up", "--yes", stdout=StringIO())
    _load_test_db(restore_files)
    assert Entry.objects.get(pk=story.pk).rev == story.rev
    assert not Entry.objects.filter(pk=later.pk).exists()
    fresh_seq = Machine.objects.get().fresh_from + 1
    assert fresh_seq > 3
    assert services.sync_now(now=NOW).sent == fresh_seq
    make_fiction("Story after the restore")
    assert services.sync_now(now=NOW).sent == fresh_seq + 1
    # Remove the declaration behind `fresh_seq + 1` so it is a middle gap that the peer asks for.
    (drive / bundle.bundle_file_name("desktop", fresh_seq)).unlink()
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 0
    services.ask_resend(machine="desktop", sequence=4, now=NOW)
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(peer_db)

    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent == fresh_seq + 2
    declaration = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq + 2)).read_bytes(), secret=SECRET
    )
    assert declaration.gives_up == 2
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent == 2
    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.get(pk=story.pk).rev == tail_rev
    assert Entry.objects.get(pk=later.pk).rev == later.rev


def test_losing_newest_restore_declaration_redeclares_and_recovers_applied_tail(
    restore_files: Path, drive: Path
) -> None:
    """When the restore declaration itself is the newest file and vanishes before the peer
    pulls it, the writer's next sync declares again from the same number without needing an ask."""
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)
    story = make_fiction("Story before the backup")
    name = services.backup_now(now=NOW - timedelta(days=1))
    assert services.sync_now(now=NOW).sent == 1
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    tail_rev = Entry.objects.get(pk=story.pk).rev
    assert services.sync_now(now=NOW).sent == 2
    later = make_fiction("Story created in the lost tail")
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    Machine.objects.update(name="laptop")
    assert services.sync_now(now=NOW).applied == 3
    _save_test_db(peer_db)
    (drive / "desktop-000002.age").unlink()
    _load_test_db(restore_files)

    call_command("restore_backup", name, "--give-up", "--yes", stdout=StringIO())
    _load_test_db(restore_files)
    fresh_seq = Machine.objects.get().fresh_from + 1
    assert fresh_seq > 3
    assert services.sync_now(now=NOW).sent == fresh_seq
    (drive / bundle.bundle_file_name("desktop", fresh_seq)).unlink()
    make_fiction("Story after the restore")
    assert services.sync_now(now=NOW).sent == fresh_seq + 1
    declaration = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", fresh_seq + 1)).read_bytes(), secret=SECRET
    )
    assert declaration.gives_up == 2
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent == 1
    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.get(pk=story.pk).rev == tail_rev
    assert Entry.objects.get(pk=later.pk).rev == later.rev


@pytest.mark.parametrize("first_reply", ["empty", "sent", "writing"])
def test_held_change_reaches_the_writer_after_the_first_send_back_snapshot(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch, first_reply: str
) -> None:
    group = vault.create_group(mode=PRIVATE, name="Synthetic group")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Synthetic tag")
    tag_change = item("vault.tag", tag.pk, base=None, rev=tag.rev,
                      record=record_now("vault.tag", tag.pk))  # fmt: skip
    writer_db = restore_files.with_name("writer.sqlite3")
    _save_test_db(writer_db)

    held = make_fiction("Story waiting on its tag")
    vault.tag_entry(held.pk, tag.pk, mode=PRIVATE, now=NOW)
    held.refresh_from_db()
    held_change = item(ENTRY_ENTITY, held.pk, base=None, rev=held.rev,
                       record=record_now(ENTRY_ENTITY, held.pk))  # fmt: skip
    forget(held.pk)
    Tag.objects.filter(pk=tag.pk).delete()
    SyncChange.objects.filter(entity_id=tag.pk).delete()
    assert services.push(now=NOW) == 1  # the group only

    changes = [held_change]
    if first_reply != "empty":
        ready = make_fiction("Story without a missing link")
        changes.append(item(ENTRY_ENTITY, ready.pk, base=None, rev=ready.rev,
                            record=record_now(ENTRY_ENTITY, ready.pk)))  # fmt: skip
        forget(ready.pk)
    deliver(drive, changes)
    assert services.apply_received(now=NOW) == 1
    assert not Entry.objects.filter(pk=held.pk).exists()
    deliver(drive, [], gives_up=1)
    assert services.apply_received(now=NOW) == 1

    def deliver_tag() -> None:
        deliver(drive, [tag_change])
        assert services.apply_received(now=NOW) == 1
        assert Entry.objects.get(pk=held.pk).rev == held.rev

    if first_reply == "writing":

        class ObservedDrive(adapters.SyncFolder):
            def write_new(self, name: str, data: bytes) -> None:
                if name == "desktop-000002.age":
                    deliver_tag()
                super().write_new(name, data)

        monkeypatch.setattr(adapters, "SyncFolder", ObservedDrive)
    first_sequence = services.push(now=NOW)
    if first_reply == "empty":
        assert first_sequence is None
    else:
        assert first_sequence == 2
        path = drive / "desktop-000002.age"
        first = bundle.read_bundle(path.read_bytes(), secret=SECRET)
        assert [row["id"] for row in first.changes] == [str(changes[1]["id"])]

    if first_reply != "writing":
        deliver_tag()
    assert services.push(now=NOW) == (2 if first_reply == "empty" else 3)
    assert services.push(now=NOW) is None

    _load_test_db(writer_db)
    # The laptop goes on: its identity file is already in the folder, so no naming here.
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert not Entry.objects.filter(pk=held.pk).exists()
    services.pull(now=NOW)
    assert services.apply_received(now=NOW) == (2 if first_reply == "empty" else 3)
    assert Entry.objects.get(pk=held.pk).rev == held.rev


def test_a_give_up_of_a_waiting_bundle_applies_the_ready_ones_before_it(
    restore_files: Path,
    drive: Path,
) -> None:
    laptop_start = restore_files.with_name("laptop-start.sqlite3")
    desktop_db = restore_files.with_name("desktop.sqlite3")
    _save_test_db(laptop_start)
    story = make_fiction("CANARY-PRIVATE given-up mark")
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(desktop_db)

    _load_test_db(laptop_start)
    Machine.objects.update(name="laptop")
    for number in range(1, 4):
        make_fiction(f"CANARY-PRIVATE laptop history {number}")
        assert services.sync_now(now=NOW).sent == number
    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=NOW)
    backup_rev = Entry.objects.get(pk=story.pk).rev
    name = services.backup_now(now=NOW)
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 4
    _save_test_db(restore_files)

    _load_test_db(desktop_db)
    assert services.pull(now=NOW) == 4
    third = drive / "laptop-000003.age"
    delayed = third.read_bytes()
    third.unlink()
    assert services.apply_received(now=NOW) == 2
    assert ReceivedBundle.objects.get(machine="laptop", sequence=4).applied_at is None
    _save_test_db(desktop_db)
    third.write_bytes(delayed)
    (drive / "laptop-000004.age").unlink()

    _load_test_db(restore_files)
    assert services.restore_backup_giving_up(name, now=NOW)
    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).sent == FRESH_NOW
    replacement = bundle.read_bundle(
        (drive / bundle.bundle_file_name("laptop", FRESH_NOW)).read_bytes(), secret=SECRET
    )
    assert replacement.gives_up == 4
    [public_edit] = replacement.changes
    assert public_edit["rev"] == str(backup_rev)
    assert public_edit["record"]["entry"]["nsfw"] is False

    _load_test_db(desktop_db)
    assert services.pull(now=NOW) == 1
    assert ReceivedBundle.objects.get(machine="laptop", sequence=3).applied_at == NOW
    assert services.apply_received(now=NOW) == 1

    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.rating, here.nsfw) == (backup_rev, 3, False)
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()


@pytest.mark.parametrize(
    ("ask_before_restore", "missing", "ask_from"), [(True, 3, 2), (False, 2, 3), (True, 2, 2)]
)
def test_peer_ask_and_restore_declaration_keep_the_lower_number(
    restore_files: Path, drive: Path, ask_before_restore: bool, missing: int, ask_from: int,
) -> None:  # fmt: skip
    make_fiction("CANARY-PRIVATE revision 1")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    for number in range(2, 4):
        make_fiction(f"CANARY-PRIVATE revision {number}")
        assert services.sync_now(now=NOW).sent == number
    if ask_before_restore:
        deliver(drive, [], asks={"desktop": ask_from})
    _save_test_db(restore_files)
    (drive / f"desktop-{missing:06d}.age").unlink()

    assert services.restore_backup_giving_up(name, now=NOW)
    _load_test_db(restore_files)
    if not ask_before_restore:
        deliver(drive, [], asks={"desktop": ask_from})

    assert Machine.objects.get().sequence == 1
    pending = GiveUp.objects.get(machine="desktop", before_sequence__isnull=True)
    assert (pending.from_sequence, pending.asked_at) == (2, NOW)
    [problem] = selectors.machine_status(mode=PRIVATE).problems
    assert problem.message == "Máy kia nhờ gửi lại từ gói 2: gửi ở lần đồng bộ tới"


def test_backup_between_two_unsent_edits_replays_the_coalesced_change(
    restore_files: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    name = services.backup_now(now=NOW)
    latest = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 4})
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert Entry.objects.get(pk=story.pk).rev == latest.rev
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_restore_replays_its_resend_without_leaving_unsent_edits(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    # The restored local edit descends from a peer rev, so no outbox chain reaches null.
    peer = record_now(ENTRY_ENTITY, story.pk)
    assert peer is not None
    peer_rev = uuid4()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story.rev,
                rev=peer_rev,
                record=with_rev(peer, peer_rev),
            )
        ],
        asks={"desktop": 1},
    )
    assert services.apply_received(now=NOW) == 1
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    name = services.backup_now(now=NOW)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 4})
    assert services.sync_now(now=NOW).sent == 2
    expected = record_now(ENTRY_ENTITY, story.pk)
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert record_now(ENTRY_ENTITY, story.pk) == expected
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert set(SyncChange.objects.values_list("bundle", flat=True)) == {1, 2}
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert services.sync_now(now=NOW).sent == FRESH_NOW
    assert set(SyncChange.objects.values_list("bundle", flat=True)) == {FRESH_NOW}
    assert services.sync_now(now=NOW).sent is None


@pytest.mark.parametrize(
    "bundle_offset_ms", [-60_000, 0, 60_000], ids=["local-later", "local-equal", "local-earlier"]
)
def test_older_own_bundle_cannot_overwrite_a_new_local_edit(
    restore_files: Path,
    drive: Path,
    bundle_offset_ms: int,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    snapshot_edit = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    snapshot = restore_files.with_name("snapshot.sqlite3")
    _save_test_db(snapshot)
    older = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    _, older_items = records.unsent_items()
    _load_test_db(snapshot)
    local = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 4})
    local_change = SyncChange.objects.get(entity_id=story.pk, rev=local.rev)
    assert local_change.base_rev == snapshot_edit.rev
    written = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
        milliseconds=local_change.pk.time + bundle_offset_ms
    )
    data = bundle.make_bundle(
        older_items, machine="desktop", sequence=2, now=written, secret=SECRET
    )
    (drive / bundle.bundle_file_name("desktop", 2)).write_bytes(data)

    result = services.sync_now(now=written + timedelta(seconds=1))

    assert result.sent == 3
    assert Entry.objects.get(pk=story.pk).rev == local.rev
    local_change.refresh_from_db()
    assert local_change.sent_at is not None
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert conflict.incoming_item()["rev"] == str(older.rev)


def test_restore_does_not_bring_back_a_record_created_and_purged_before_push(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện tạo rồi xóa hẳn CANARY-PRIVATE")
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    name = services.backup_now(now=NOW)
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    pushed = services.sync_now(now=NOW).sent
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert services.sync_now(now=NOW).sent == FRESH_NOW
    sent_fresh = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", FRESH_NOW)).read_bytes(), secret=SECRET
    )
    assert (sent_fresh.gives_up, sent_fresh.changes) == (2, [])
    assert services.sync_now(now=NOW).sent is None
    assert pushed == 1


def test_resend_after_restore_carries_replayed_record_with_its_earlier_revs(
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW)
    story = make_fiction("Truyện tạo sau sao lưu CANARY-PRIVATE")
    edited = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 7})
    revs = set(SyncChange.objects.filter(entity_id=story.pk).values_list("rev", flat=True))
    assert len(revs) >= 3
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    deliver(drive, [], asks={"desktop": 1})
    sent = services.sync_now(now=NOW).sent
    assert sent == FRESH_NOW
    resent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", sent)).read_bytes(), secret=SECRET
    )
    assert resent.gives_up == 1
    [carried] = resent.changes
    assert (carried["entity"], carried["id"], carried["operation"]) == (
        ENTRY_ENTITY,
        str(story.pk),
        "upsert",
    )
    assert (carried["base_rev"], carried["rev"]) == (None, str(edited.rev))
    assert set(carried["earlier_revs"]) == {str(rev) for rev in revs} - {str(edited.rev)}
    assert carried["record"]["module"]["row"]["chapter_count"] == 7


def test_resend_after_restore_carries_replayed_purge_as_a_tombstone(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện sẽ xóa sau sao lưu CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    revs = set(SyncChange.objects.filter(entity_id=story.pk).values_list("rev", flat=True))
    tombstone_rev = SyncChange.objects.get(entity_id=story.pk, operation="tombstone").rev
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert not Entry.objects.filter(pk=story.pk).exists()

    deliver(drive, [], asks={"desktop": 2})
    sent = services.sync_now(now=NOW).sent
    assert sent == FRESH_NOW
    resent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", sent)).read_bytes(), secret=SECRET
    )
    assert resent.gives_up == 2
    [carried] = resent.changes
    assert (carried["entity"], carried["id"], carried["operation"]) == (
        ENTRY_ENTITY,
        str(story.pk),
        "tombstone",
    )
    assert (carried["base_rev"], carried["rev"], carried["record"]) == (
        None,
        str(tombstone_rev),
        None,
    )
    assert set(carried["earlier_revs"]) == {str(rev) for rev in revs} - {str(tombstone_rev)}


def test_held_own_item_applied_on_retry_is_recorded_for_resend(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện chờ bản máy kia CANARY-PRIVATE")
    initial_revs = set(SyncChange.objects.filter(entity_id=story.pk).values_list("rev", flat=True))
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    peer_record = record_now(ENTRY_ENTITY, story.pk)
    assert peer_record is not None
    laptop_rev = uuid4()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story.rev,
                rev=laptop_rev,
                record=with_rev(peer_record, laptop_rev),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    first_own = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 4})
    second_own = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 5})
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert Entry.objects.get(pk=story.pk).rev == second_own.rev
    assert Conflict.objects.get(entity_id=story.pk).closed_how == "applied"
    recorded = SyncChange.objects.get(entity_id=story.pk, rev=second_own.rev)
    assert (recorded.base_rev, recorded.operation, recorded.bundle) == (
        laptop_rev,
        "upsert",
        2,
    )
    assert recorded.sent_at is not None
    applied = AppliedChange.objects.get(machine="desktop", sequence=2, entity_id=story.pk)
    assert set(applied.revs) == set(map(str, (laptop_rev, first_own.rev, second_own.rev)))

    deliver(drive, [], asks={"desktop": 2})
    sent = services.sync_now(now=NOW).sent
    assert sent == FRESH_NOW
    resent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", sent)).read_bytes(), secret=SECRET
    )
    assert resent.gives_up == 2
    [carried] = resent.changes
    assert (carried["id"], carried["base_rev"], carried["rev"]) == (
        str(story.pk),
        None,
        str(second_own.rev),
    )
    assert set(carried["earlier_revs"]) == {
        *map(str, initial_revs),
        str(laptop_rev),
        str(first_own.rev),
    }


def test_resend_from_a_replayed_resend_bundle_carries_the_record_and_keeps_one_row(
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW)
    story = make_fiction("Truyện gửi lại hai lần CANARY-PRIVATE")
    edited = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 6})
    revs = set(SyncChange.objects.filter(entity_id=story.pk).values_list("rev", flat=True))
    assert services.sync_now(now=NOW).sent == 1
    deliver(drive, [], asks={"desktop": 1})
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)
    # The old ask is no longer readable; only the new ask from bundle 2 arrives later.
    (drive / bundle.bundle_file_name("laptop", 1)).unlink()

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    rows = list(SyncChange.objects.filter(entity_id=story.pk, rev=edited.rev))
    assert len(rows) == 1
    assert rows[0].bundle == 2

    deliver(drive, [], asks={"desktop": 2})
    sent = services.sync_now(now=NOW).sent
    assert sent == FRESH_NOW
    resent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", sent)).read_bytes(), secret=SECRET
    )
    assert resent.gives_up == 1
    [carried] = resent.changes
    assert (carried["entity"], carried["id"], carried["base_rev"], carried["rev"]) == (
        ENTRY_ENTITY,
        str(story.pk),
        None,
        str(edited.rev),
    )
    assert set(carried["earlier_revs"]) == {str(rev) for rev in revs} - {str(edited.rev)}


def test_resend_after_restore_carries_a_delete_that_continued_a_held_creation(
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW)
    group = vault.create_group(mode=PRIVATE, name="Nhóm máy kia CANARY-PRIVATE")
    group_item = item(
        "vault.taggroup",
        group.pk,
        base=None,
        rev=group.rev,
        record=record_now("vault.taggroup", group.pk),
    )
    type(group).objects.filter(pk=group.pk).delete()
    SyncChange.objects.filter(entity_id=group.pk).delete()
    deliver(drive, [group_item])
    assert services.apply_received(now=NOW) == 1

    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag tạm CANARY-PRIVATE")
    vault.rename_tag(tag.pk, mode=PRIVATE, name="Tag sửa CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    vault.delete_tag(tag.pk, mode=PRIVATE)
    revs = set(SyncChange.objects.filter(entity_id=tag.pk).values_list("rev", flat=True))
    tombstone_rev = SyncChange.objects.get(entity_id=tag.pk, operation="tombstone").rev
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert not Tag.objects.filter(pk=tag.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    rows = list(SyncChange.objects.filter(entity_id=tag.pk, rev=tombstone_rev))
    assert len(rows) == 1
    assert rows[0].bundle == 2

    deliver(drive, [], asks={"desktop": 2})
    sent = services.sync_now(now=NOW).sent
    assert sent == FRESH_NOW
    resent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", sent)).read_bytes(), secret=SECRET
    )
    assert resent.gives_up == 2
    [carried] = resent.changes
    assert (carried["entity"], carried["id"], carried["operation"]) == (
        "vault.tag",
        str(tag.pk),
        "tombstone",
    )
    assert (carried["base_rev"], carried["rev"], carried["record"]) == (
        None,
        str(tombstone_rev),
        None,
    )
    assert set(carried["earlier_revs"]) == {str(rev) for rev in revs} - {str(tombstone_rev)}


def test_crash_bundle_of_an_image_is_stale_after_edit_and_keep_here_resend(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện có ảnh crash CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    [photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
    )
    _, crash_items = records.unsent_items()
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    photo.refresh_from_db()
    edited_rev = photo.rev

    story_base = Entry.objects.get(pk=story.pk).rev
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    local_story_rev = Entry.objects.get(pk=story.pk).rev
    gone_rev = uuid4()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story_base,
                rev=gone_rev,
                record=None,
                operation="tombstone",
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    services.keep_here(
        conflict.pk,
        mode=PRIVATE,
        seen=services.Seen(here=local_story_rev, there=gone_rev, new_here=detail.new_here_digest),
        now=NOW,
    )
    _write_own(drive, 2, *crash_items)

    result = services.sync_now(now=NOW)

    assert result.sent == 3
    assert Media.objects.get(pk=photo.pk).rev == edited_rev
    assert not Conflict.objects.filter(entity_id=photo.pk, closed_at__isnull=True).exists()


def test_an_own_item_at_the_rev_already_here_writes_nothing(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện đã có ở đây CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    before = record_now(ENTRY_ENTITY, story.pk)
    replayed = record_now(ENTRY_ENTITY, story.pk)
    assert replayed is not None
    replayed["entry"]["rating"] = 5  # never so for real: it would show a write
    _write_own(drive, 2, item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=replayed))

    assert services.sync_now(now=NOW).applied == 1
    assert record_now(ENTRY_ENTITY, story.pk) == before
    assert not Conflict.objects.exists()
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()


def test_held_own_image_sent_again_on_the_same_rev_ends_as_sent(
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW - timedelta(days=1))
    story = make_fiction("Truyện có ảnh chờ CANARY-PRIVATE")
    story_copy = record_now(ENTRY_ENTITY, story.pk)
    assert story_copy is not None
    forget(story.pk)
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=None, rev=story.rev, record=story_copy)])
    assert services.apply_received(now=NOW) == 1

    [_, photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color="blue")), upload(data=private_picture())],
    )
    rev_a = photo.rev
    photo_at_a = record_now("media.media", photo.pk)
    assert photo_at_a is not None
    assert services.sync_now(now=NOW).sent == 1

    media_services.set_primary(photo.pk, mode=PRIVATE, primary=True)
    photo.refresh_from_db()
    rev_b = photo.rev
    assert photo.is_primary
    assert services.sync_now(now=NOW).sent == 2

    peer_rev = uuid4()
    deliver(
        drive,
        [
            item(
                "media.media",
                photo.pk,
                base=rev_a,
                rev=peer_rev,
                record=with_rev(photo_at_a, peer_rev),
            )
        ],
        asks={"desktop": 2},
    )
    assert services.apply_received(now=NOW) == 1
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)
    (drive / bundle.bundle_file_name("laptop", 2)).unlink()

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    photo.refresh_from_db()
    assert (photo.rev, photo.is_primary) == (rev_b, True)


def test_held_own_story_sent_again_on_the_same_rev_ends_as_sent(
    restore_files: Path,
    drive: Path,
) -> None:
    name = services.backup_now(now=NOW)
    group = vault.create_group(mode=PRIVATE, name="Nhóm tag chờ CANARY-PRIVATE")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag chờ CANARY-PRIVATE")
    group_item = item(
        "vault.taggroup",
        group.pk,
        base=None,
        rev=group.rev,
        record=record_now("vault.taggroup", group.pk),
    )
    tag_item = item(
        "vault.tag", tag.pk, base=None, rev=tag.rev, record=record_now("vault.tag", tag.pk)
    )
    Tag.objects.filter(pk=tag.pk).delete()
    type(group).objects.filter(pk=group.pk).delete()
    SyncChange.objects.filter(entity_id__in=[group.pk, tag.pk]).delete()
    deliver(drive, [group_item, tag_item])
    assert services.apply_received(now=NOW) == 1

    story = make_fiction("Truyện chờ tag CANARY-PRIVATE")
    early_rev = story.rev
    early_record = record_now(ENTRY_ENTITY, story.pk)
    assert early_record is not None
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    story.refresh_from_db()
    tagged_rev = story.rev
    assert services.sync_now(now=NOW).sent == 1

    hide_rev = uuid4()
    early_record["entry"]["nsfw"] = True
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=early_rev,
                rev=hide_rev,
                record=with_rev(early_record, hide_rev),
            )
        ],
        asks={"desktop": 1},
    )
    assert services.apply_received(now=NOW) == 1
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)
    (drive / bundle.bundle_file_name("laptop", 2)).unlink()

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert Entry.objects.get(pk=story.pk).rev == tagged_rev
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    # The laptop's mark had not waited, so the version sent again has it.
    assert Entry.objects.get(pk=story.pk).nsfw
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()


def _sent_then_deleted_there(machines: TwoMachines, title: str) -> tuple[Entry, UUID]:
    """A story both machines had, deleted on the laptop: its tombstone waits in the folder."""
    story = make_fiction(title)
    machines.sync_both()
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 1
    gone_rev = SyncChange.objects.get(entity_id=story.pk, operation="tombstone").rev
    machines.on("desktop")
    return story, gone_rev


def _assert_kept_story_and_image_reach_the_other_machine(
    machines: TwoMachines, drive: Path, story_id: UUID, photo: Media
) -> None:
    """Bundle 3 carries the kept story; the image left in the crash bundle at the same rev."""
    kept_rev = Entry.objects.get(pk=story_id).rev
    opened = _assert_pushed_revs_match_records(drive, 3)
    assert str(kept_rev) in [row["rev"] for row in opened.changes if row["id"] == str(story_id)]
    here = Media.objects.get(pk=photo.pk)
    assert (here.rev, here.is_primary) == (photo.rev, True)
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert not Conflict.objects.filter(entity_id=photo.pk).exists()
    kept_story = record_now(ENTRY_ENTITY, story_id)
    kept_image = record_now("media.media", photo.pk)

    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 2
    assert record_now(ENTRY_ENTITY, story_id) == kept_story
    assert record_now("media.media", photo.pk) == kept_image
    there = Media.objects.get(pk=photo.pk)
    assert (there.rev, there.is_primary) == (photo.rev, True)
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_keep_here_before_crash_bundle_receipt_sends_the_story_and_keeps_its_image(
    restore_files: Path,
    drive: Path,
) -> None:
    machines = TwoMachines(restore_files.parent)
    story, gone_rev = _sent_then_deleted_there(
        machines, "Truyện có ảnh crash trước nhận CANARY-PRIVATE"
    )

    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    local_story_rev = Entry.objects.get(pk=story.pk).rev
    [photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
    )
    _, crash_items = records.unsent_items()
    _write_own(drive, 2, *crash_items)

    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    services.keep_here(
        conflict.pk,
        mode=PRIVATE,
        seen=services.Seen(here=local_story_rev, there=gone_rev, new_here=detail.new_here_digest),
        now=NOW,
    )

    result = services.sync_now(now=NOW)

    assert result.sent == 3
    _assert_kept_story_and_image_reach_the_other_machine(machines, drive, story.pk, photo)


def test_crash_bundle_ordinary_change_is_still_marked_sent_on_receipt(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện có ảnh crash bình thường CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1

    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    [photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
    )
    _, crash_items = records.unsent_items()
    _write_own(drive, 2, *crash_items)

    result = services.sync_now(now=NOW)

    assert result.sent is None
    assert not SyncChange.objects.filter(sent_at__isnull=True).exists()
    assert set(SyncChange.objects.filter(entity_id=photo.pk).values_list("bundle", flat=True)) == {
        2
    }


def test_keep_here_between_crash_bundle_receipt_and_apply_sends_the_story_and_keeps_its_image(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machines = TwoMachines(restore_files.parent)
    story, gone_rev = _sent_then_deleted_there(
        machines, "Truyện có ảnh crash giữa nhận và áp dụng CANARY-PRIVATE"
    )

    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    local_story_rev = Entry.objects.get(pk=story.pk).rev
    [photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
    )
    _, crash_items = records.unsent_items()
    _write_own(drive, 2, *crash_items)
    crash_file = drive / bundle.bundle_file_name("desktop", 2)
    crash_bytes = crash_file.read_bytes()

    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)

    class DisappearingCrashFile(adapters.SyncFolder):
        def read(self, filename: str) -> bytes:
            data = super().read(filename)
            if filename == crash_file.name:
                crash_file.unlink()
            return data

    with monkeypatch.context() as mp:
        mp.setattr(adapters, "sync_folder", lambda: DisappearingCrashFile(drive))
        assert services.sync_now(now=NOW).sent is None
    assert ReceivedBundle.objects.get(machine="desktop", sequence=2).applied_at is None

    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    services.keep_here(
        conflict.pk,
        mode=PRIVATE,
        seen=services.Seen(here=local_story_rev, there=gone_rev, new_here=detail.new_here_digest),
        now=NOW,
    )
    crash_file.write_bytes(crash_bytes)

    result = services.sync_now(now=NOW)

    assert result.sent == 3
    _assert_kept_story_and_image_reach_the_other_machine(machines, drive, story.pk, photo)


def test_local_purge_after_restore_closes_held_own_delete_conflict(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện xóa lại sau khôi phục CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)

    peer_record = record_now(ENTRY_ENTITY, story.pk)
    assert peer_record is not None
    laptop_rev = uuid4()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story.rev,
                rev=laptop_rev,
                record=with_rev(peer_record, laptop_rev),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)
    (drive / bundle.bundle_file_name("laptop", 1)).unlink()

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()

    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    for _ in range(3):
        services.sync_now(now=NOW)

    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()


def test_deleted_resent_image_conflict_closes_after_restore(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện xóa ảnh trước khi gửi CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
    )
    story_base = Entry.objects.get(pk=story.pk).rev
    photo_base = photo.rev
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)

    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    local_story_rev = Entry.objects.get(pk=story.pk).rev
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    gone_rev = uuid4()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story_base,
                rev=gone_rev,
                record=None,
                operation="tombstone",
                took=[{"entity": "media.media", "id": str(photo.pk), "revs": [str(photo_base)]}],
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    services.keep_here(
        conflict.pk,
        mode=PRIVATE,
        seen=services.Seen(here=local_story_rev, there=gone_rev, new_here=detail.new_here_digest),
        now=NOW,
    )
    media_services.trash_media(photo.pk, mode=PRIVATE, now=NOW)
    media_services.purge_media(photo.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert not Media.objects.filter(pk=photo.pk).exists()
    assert not Conflict.objects.filter(entity_id=photo.pk, closed_at__isnull=True).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def _assert_pushed_revs_match_records(drive: Path, sequence: int) -> bundle.Bundle:
    opened = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", sequence)).read_bytes(), secret=SECRET
    )
    for row in opened.changes:
        if row["record"] is not None:
            assert row["rev"] == str(records.record_rev(row["record"]))
    return opened


def _prepare_story_with_unsent_image_resend(drive: Path) -> tuple[Entry, Media, UUID]:
    """Push story + image rev R in bundle 1, then keep_here so an unsent resend of R waits."""
    story = make_fiction("Truyện gửi lại ảnh CANARY-PRIVATE")
    [photo] = media_services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
    )
    rev_r = photo.rev
    story_base = Entry.objects.get(pk=story.pk).rev
    assert services.sync_now(now=NOW).sent == 1

    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    local_story_rev = Entry.objects.get(pk=story.pk).rev
    gone_rev = uuid4()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=story_base,
                rev=gone_rev,
                record=None,
                operation="tombstone",
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    detail = selectors.conflict_detail(conflict.pk, mode=PRIVATE)
    assert detail is not None
    services.keep_here(
        conflict.pk,
        mode=PRIVATE,
        seen=services.Seen(here=local_story_rev, there=gone_rev, new_here=detail.new_here_digest),
        now=NOW,
    )
    return story, photo, rev_r


def test_restore_clears_unsent_resend_covered_by_later_edit_and_peer_accepts_next_push(
    restore_files: Path,
    drive: Path,
) -> None:
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)
    story, photo, rev_r = _prepare_story_with_unsent_image_resend(drive)
    name = services.backup_now(now=NOW)

    media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    photo.refresh_from_db()
    rev_s = photo.rev
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    # The laptop goes on: its identity file is already in the folder, so no naming here.
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    assert services.sync_now(now=NOW).applied == 3
    assert Media.objects.get(pk=photo.pk).rev == rev_s
    _save_test_db(peer_db)
    _load_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert Media.objects.get(pk=photo.pk).rev == rev_s
    assert not SyncChange.objects.filter(
        entity_id=photo.pk, rev=rev_r, sent_at__isnull=True
    ).exists()

    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    assert services.sync_now(now=NOW).sent == FRESH_NOW
    pushed = _assert_pushed_revs_match_records(drive, FRESH_NOW)
    assert [row["id"] for row in pushed.changes] == [str(story.pk)]

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not SyncProblem.objects.exists()
    assert Entry.objects.get(pk=story.pk).rating == 5


def test_crash_bundle_carrying_edit_s_clears_unsent_resend_r(
    restore_files: Path,
    drive: Path,
) -> None:
    story, photo, rev_r = _prepare_story_with_unsent_image_resend(drive)
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    photo.refresh_from_db()
    rev_s = photo.rev
    _, crash_items = records.unsent_items()
    _write_own(drive, 2, *crash_items)

    result = services.sync_now(now=NOW)

    assert result.sent is None
    assert Media.objects.get(pk=photo.pk).rev == rev_s
    assert not SyncChange.objects.filter(
        entity_id=photo.pk, rev=rev_r, sent_at__isnull=True
    ).exists()

    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    assert services.sync_now(now=NOW).sent == 3
    _assert_pushed_revs_match_records(drive, 3)


def test_restore_clears_unsent_resend_r_when_next_bundle_sends_s_based_on_r(
    restore_files: Path,
    drive: Path,
) -> None:
    story, photo, rev_r = _prepare_story_with_unsent_image_resend(drive)
    name = services.backup_now(now=NOW)

    assert services.sync_now(now=NOW).sent == 2
    media_services.set_primary(photo.pk, mode=PRIVATE, primary=False)
    photo.refresh_from_db()
    rev_s = photo.rev
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert Media.objects.get(pk=photo.pk).rev == rev_s
    assert not SyncChange.objects.filter(
        entity_id=photo.pk, rev=rev_r, sent_at__isnull=True
    ).exists()
    assert services.sync_now(now=NOW).sent == FRESH_NOW
    assert _assert_pushed_revs_match_records(drive, FRESH_NOW).changes == []
    assert services.sync_now(now=NOW).sent is None

    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    assert services.sync_now(now=NOW).sent == FRESH_NOW + 1
    _assert_pushed_revs_match_records(drive, FRESH_NOW + 1)


def test_restore_clears_unsent_resend_r_when_peer_edits_from_r_to_t(
    restore_files: Path,
    drive: Path,
) -> None:
    story, photo, rev_r = _prepare_story_with_unsent_image_resend(drive)
    name = services.backup_now(now=NOW)

    assert services.sync_now(now=NOW).sent == 2
    photo_record = record_now("media.media", photo.pk)
    assert photo_record is not None
    rev_t = uuid4()
    photo_record["row"]["is_primary"] = False
    deliver(
        drive,
        [
            item(
                "media.media",
                photo.pk,
                base=rev_r,
                rev=rev_t,
                record=with_rev(photo_record, rev_t),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert Media.objects.get(pk=photo.pk).rev == rev_t
    assert not SyncChange.objects.filter(
        entity_id=photo.pk, rev=rev_r, sent_at__isnull=True
    ).exists()
    assert services.sync_now(now=NOW).sent == FRESH_NOW
    assert _assert_pushed_revs_match_records(drive, FRESH_NOW).changes == []
    assert services.sync_now(now=NOW).sent is None

    vault.set_rating(story.pk, mode=PRIVATE, rating=5, now=NOW)
    assert services.sync_now(now=NOW).sent == FRESH_NOW + 1
    _assert_pushed_revs_match_records(drive, FRESH_NOW + 1)


def test_held_own_upsert_merges_held_base_when_same_rev_arrives_with_base_none(
    restore_files: Path,
    drive: Path,
) -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm gộp lịch sử CANARY-PRIVATE")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="Tag gộp lịch sử CANARY-PRIVATE")
    story = make_fiction("Truyện gộp lịch sử CANARY-PRIVATE")
    rev_x = story.rev
    record_at_x = record_now(ENTRY_ENTITY, story.pk)
    vault.tag_entry(story.pk, tag.pk, mode=PRIVATE, now=NOW)
    story.refresh_from_db()
    rev_r = story.rev
    record_at_r = record_now(ENTRY_ENTITY, story.pk)
    group_item = item(
        "vault.taggroup",
        group.pk,
        base=None,
        rev=group.rev,
        record=record_now("vault.taggroup", group.pk),
    )
    tag_item = item(
        "vault.tag", tag.pk, base=None, rev=tag.rev, record=record_now("vault.tag", tag.pk)
    )
    assert record_at_x is not None
    assert record_at_r is not None
    forget(story.pk)
    Tag.objects.filter(pk=tag.pk).delete()
    type(group).objects.filter(pk=group.pk).delete()
    SyncChange.objects.filter(entity_id__in=[group.pk, tag.pk]).delete()

    machine = Machine.objects.get()
    drive.mkdir(parents=True, exist_ok=True)
    (drive / bundle.machine_file_name(machine.name)).write_bytes(
        bundle.make_machine_file(machine=machine.name, machine_id=machine.machine_id, secret=SECRET)
    )
    _write_own(drive, 1, item(ENTRY_ENTITY, story.pk, base=rev_x, rev=rev_r, record=record_at_r))
    _write_own(drive, 2, item(ENTRY_ENTITY, story.pk, base=None, rev=rev_r, record=record_at_r))
    assert services.sync_now(now=NOW).applied == 2

    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True).incoming_item()
    assert held["base_rev"] is None
    assert str(rev_x) in held["earlier_revs"]

    deliver(
        drive,
        [
            item(ENTRY_ENTITY, story.pk, base=None, rev=rev_x, record=record_at_x),
            group_item,
            tag_item,
        ],
    )
    assert services.sync_now(now=NOW).applied == 1

    assert Entry.objects.get(pk=story.pk).rev == rev_r
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()


def test_push_sends_a_local_change_even_with_an_open_own_conflict(
    restore_files: Path,
    drive: Path,
) -> None:
    blank = restore_files.with_name("blank.sqlite3")
    _save_test_db(blank)
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    base = restore_files.with_name("base.sqlite3")
    _save_test_db(base)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    assert services.sync_now(now=NOW).sent == 2
    _load_test_db(base)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    services.sync_now(now=NOW)
    assert Conflict.objects.filter(machine="desktop", entity_id=story.pk, closed_at=None).exists()
    _save_test_db(restore_files)
    _load_test_db(blank)
    Machine.objects.update(name="laptop", machine_id=LAPTOP_ID)
    services.sync_now(now=NOW)
    before = record_now(ENTRY_ENTITY, story.pk)
    peer = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer)
    _load_test_db(restore_files)

    marked = vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=NOW)
    sent = services.sync_now(now=NOW).sent

    assert sent is not None
    opened = bundle.read_bundle((drive / bundle.bundle_file_name("desktop", sent)).read_bytes(),
                                secret=SECRET)  # fmt: skip
    assert [row["rev"] for row in opened.changes] == [str(marked.rev)]
    _load_test_db(peer)
    services.sync_now(now=NOW)
    # The peer has the change of the other branch: that version waits there, its mark does not.
    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.incoming_item()["rev"] == str(marked.rev)
    assert before is not None
    before["entry"]["nsfw"] = True
    assert record_now(ENTRY_ENTITY, story.pk) == before


def test_crash_written_own_bundle_is_stale_after_a_further_local_edit(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    stale = vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=NOW)
    stamp = SyncChange.objects.get(entity_id=story.pk, rev=stale.rev).pk.time
    _, changes = records.unsent_items()
    written = datetime.fromtimestamp(stamp / 1000, UTC)
    data = bundle.make_bundle(changes, machine="desktop", sequence=2, now=written, secret=SECRET)
    (drive / "desktop-000002.age").write_bytes(data)
    latest = vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=False, now=NOW)
    assert SyncChange.objects.get(entity_id=story.pk, rev=latest.rev).pk.time > stamp

    assert services.sync_now(now=written).sent == 3

    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert Entry.objects.get(pk=story.pk).rev == latest.rev
    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    opened = bundle.read_bundle((drive / "desktop-000003.age").read_bytes(), secret=SECRET)
    assert [row["rev"] for row in opened.changes] == [str(latest.rev)]


def test_restore_keeps_a_hide_that_wasnt_in_the_interrupted_push(
    restore_files: Path,
    drive: Path,
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    make_fiction("Đã vào gói CANARY-PRIVATE")
    _, snapshot = records.unsent_items()
    vault.set_nsfw(public.pk, mode=PRIVATE, nsfw=True, now=NOW)
    name = services.backup_now(now=NOW)
    _write_own(drive, 2, *snapshot)
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)
    assert SyncChange.objects.filter(entity_id=public.pk, sent_at__isnull=True).exists()
    assert services.sync_now(now=NOW).sent == FRESH_NOW
    resend = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", FRESH_NOW)).read_bytes(), secret=SECRET
    )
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
    drive.mkdir(parents=True, exist_ok=True)
    data = bundle.make_bundle(rows, machine="desktop", sequence=sequence, now=NOW, secret=SECRET)
    (drive / bundle.bundle_file_name("desktop", sequence)).write_bytes(data)


def test_restore_succeeds_when_a_peer_file_disappears_after_receipt(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    record = record_now(ENTRY_ENTITY, public.pk)
    assert record is not None
    record["entry"]["nsfw"] = True
    rev = uuid4()
    hide = item(ENTRY_ENTITY, public.pk, base=public.rev, rev=rev, record=with_rev(record, rev))
    deliver(drive, [hide])
    peer_file = drive / bundle.bundle_file_name("laptop", 1)

    class DisappearingFolder(adapters.SyncFolder):
        def read(self, filename: str) -> bytes:
            data = super().read(filename)
            if filename == peer_file.name:
                peer_file.unlink()
            return data

    monkeypatch.setattr(adapters, "sync_folder", lambda: DisappearingFolder(drive))
    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert ReceivedBundle.objects.get(machine="laptop", sequence=1).applied_at is None
    assert SyncProblem.objects.filter(
        machine="laptop", sequence=1, kind=ProblemKind.CANNOT_APPLY
    ).exists()
    here = Entry.objects.get(pk=public.pk)
    assert (here.rev, here.nsfw) == (public.rev, False)


def test_peer_bundles_apply_after_a_sibling_of_a_held_own_change_is_skipped(
    restore_files: Path, drive: Path
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    record = record_now(ENTRY_ENTITY, public.pk)
    assert record is not None
    own_rev, peer_rev = uuid4(), uuid4()
    _write_own(drive, 2, item(ENTRY_ENTITY, public.pk, base=uuid4(), rev=own_rev,
                            record=with_rev(record, own_rev)))  # fmt: skip
    assert services.sync_now(now=NOW).applied == 1
    conflict = Conflict.objects.get(entity_id=public.pk, machine="desktop", closed_at__isnull=True)

    record["entry"]["nsfw"] = True
    sibling = item(ENTRY_ENTITY, public.pk, base=uuid4(), rev=peer_rev,
                   record=with_rev(record, peer_rev))  # fmt: skip
    deliver(drive, [sibling])

    other = make_fiction("Bản khác CANARY-PRIVATE")
    other_data = record_now(ENTRY_ENTITY, other.pk)
    assert other_data is not None
    second_rev, third_rev = uuid4(), uuid4()
    deliver(drive, [item(ENTRY_ENTITY, other.pk, base=other.rev, rev=second_rev,
                         record=with_rev(other_data, second_rev))])  # fmt: skip
    deliver(drive, [item(ENTRY_ENTITY, other.pk, base=second_rev, rev=third_rev,
                         record=with_rev(other_data, third_rev))])  # fmt: skip

    assert services.sync_now(now=NOW).applied == 3

    conflict.refresh_from_db()
    assert conflict.closed_at is None
    assert conflict.incoming_item()["rev"] == str(own_rev)
    here = Entry.objects.get(pk=public.pk)
    assert (here.rev, here.nsfw) == (public.rev, True)  # only the sibling's mark arrives
    assert Entry.objects.get(pk=other.pk).rev == third_rev
    assert ReceivedBundle.objects.filter(machine="laptop", applied_at__isnull=False).count() == 3
    assert not SyncProblem.objects.filter(machine="laptop").exists()


def test_peer_continues_a_held_own_change_and_later_peer_bundle_applies(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE")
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


def test_restore_keeps_an_own_pending_revision_without_blocking_the_peer(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    shared = record_now(ENTRY_ENTITY, story.pk)
    assert shared is not None
    own_edit = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    assert services.sync_now(now=NOW).sent == 2
    peer = uuid4()
    shared["entry"]["nsfw"] = True
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=peer,
                         record=with_rev(shared, peer))])  # fmt: skip
    assert services.apply_received(now=NOW) == 1
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    seen = services.Seen(here=own_edit.rev, there=peer, nsfw=True)
    services.keep_here(conflict.pk, mode=PRIVATE, seen=seen, now=NOW)
    kept = Entry.objects.get(pk=story.pk).rev
    assert services.sync_now(now=NOW).sent == 3
    second = make_fiction("Bản mới từ máy kia CANARY-PRIVATE")
    record = record_now(ENTRY_ENTITY, second.pk)
    assert record is not None
    forget(second.pk)
    deliver(drive, [item(ENTRY_ENTITY, second.pk, base=None, rev=second.rev, record=record)])
    _save_test_db(restore_files)

    assert services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.machine == "desktop"
    assert held.incoming_item()["rev"] == str(kept)
    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.nsfw) == (own_edit.rev, True)  # marked again by the laptop's version
    assert Entry.objects.get(pk=second.pk).rev == second.rev
    assert ReceivedBundle.objects.filter(machine="laptop", applied_at__isnull=False).count() == 2
    assert not SyncProblem.objects.filter(machine="laptop").exists()


def test_peer_edit_waiting_on_a_missing_own_bundle_retries_at_exact_base(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE")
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
    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.nsfw) == (story.rev, True)  # the edit waits, its mark does not
    _write_own(drive, 2)
    assert services.sync_now(now=NOW).applied == 2

    here = Entry.objects.get(pk=story.pk)
    assert (here.rev, here.nsfw) == (peer_rev, True)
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
    tombstone_rev = SyncChange.objects.get(entity_id=story.pk, operation="tombstone").rev
    assert services.sync_now(now=NOW).sent == 1
    deliver(drive, [], asks={"desktop": 1})
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    services.restore_backup(name, now=NOW)
    _load_test_db(restore_files)

    assert not Entry.objects.filter(pk=story.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert SyncChange.objects.get(entity_id=story.pk, rev=tombstone_rev).bundle == 2


def test_own_give_up_does_not_hide_a_deleted_record_from_a_given_up_own_file(
    restore_files: Path, drive: Path
) -> None:
    story = make_fiction("Truyện xóa trong gói bỏ hẳn")
    other = make_fiction("Truyện sửa ở gói mất")
    assert services.sync_now(now=NOW - timedelta(days=1)).sent == 1
    name = services.backup_now(now=NOW - timedelta(days=1))
    story_rev = story.rev

    update_fiction(other.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    assert services.sync_now(now=NOW).sent == 2
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)

    (drive / "desktop-000002.age").unlink()
    call_command("restore_backup", name, "--give-up", "--yes", stdout=StringIO())
    _load_test_db(restore_files)

    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=story.pk).rev == story_rev
    assert not SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True).exists()


# --- what the restore leaves behind (S8c) -----------------------------------------------------


def _left_behind(name: str) -> services.LeftBehind:
    """What the owner is told before "yes"; the answer is "no", so nothing changes."""
    seen: list[services.LeftBehind] = []

    def look(choice: services.RestoreChoice) -> bool:
        seen.append(choice.left_behind)
        return False

    assert not services.restore_backup(name, now=NOW, confirm=look)
    [left_behind] = seen
    return left_behind


def _backup_after_a_first_sync() -> str:
    """With the identity file in the folder, which another machine's database is checked by."""
    make_fiction("Truyện đầu CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    return services.backup_now(now=NOW)


def _another_machine_id(path: Path) -> None:
    execute(path, "UPDATE sync_machine SET machine_id = ?", uuid4().hex)


def _damaged_machine_row(path: Path) -> None:
    execute(path, "UPDATE sync_machine SET machine_id = 'not an id'")


def test_an_unsent_change_made_after_the_backup_is_left_behind(restore_files: Path) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Truyện sau CANARY-PRIVATE")
    _save_test_db(restore_files)
    assert _left_behind(name) is services.LeftBehind.SOME


def test_an_unsent_change_made_before_the_backup_is_in_the_copy(restore_files: Path) -> None:
    make_fiction("Truyện trước CANARY-PRIVATE")
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    assert _left_behind(name) is services.LeftBehind.NONE


def test_nothing_is_left_behind_when_everything_was_sent(restore_files: Path) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Truyện đã gửi CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(restore_files)
    assert _left_behind(name) is services.LeftBehind.NONE


@pytest.mark.parametrize(
    ("bundle_number", "expected"),
    [(1, services.LeftBehind.NONE), (None, services.LeftBehind.SOME)],
)
def test_a_second_sending_is_no_loss_only_when_a_bundle_carried_the_rev(
    restore_files: Path, bundle_number: int | None, expected: services.LeftBehind
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Truyện gửi lại CANARY-PRIVATE")  # its revs are not in the copy
    for change in list(SyncChange.objects.filter(sent_at__isnull=True)):
        SyncChange.objects.create(
            entity=change.entity,
            entity_id=change.entity_id,
            base_rev=change.base_rev,
            rev=change.rev,
            operation=change.operation,
            sent_at=NOW,
            bundle=bundle_number,
        )
    _save_test_db(restore_files)
    assert _left_behind(name) is expected


@pytest.mark.parametrize("has_waiting", [True, False])
@pytest.mark.parametrize("made_foreign", [_another_machine_id, _damaged_machine_row])
def test_a_bundle_waiting_in_a_database_not_of_the_backups_machine_is_left_behind(
    restore_files: Path, made_foreign: Callable[[Path], None], has_waiting: bool
) -> None:
    name = _backup_after_a_first_sync()
    if has_waiting:
        OutgoingBundle.objects.create(sequence=2, data=b"waiting", created_at=NOW)
    _save_test_db(restore_files)
    made_foreign(restore_files)
    expected = services.LeftBehind.SOME if has_waiting else services.LeftBehind.NONE
    assert _left_behind(name) is expected


def test_another_machines_backup_over_this_one_leaves_its_changes_behind(
    restore_files: Path,
) -> None:
    name = _backup_after_a_first_sync()
    make_fiction("Truyện của máy kia CANARY-PRIVATE")
    _save_test_db(restore_files)
    _another_machine_id(restore_files)
    assert _left_behind(name) is services.LeftBehind.SOME


def test_nothing_is_left_behind_without_an_old_database(restore_files: Path) -> None:
    name = _backup_after_a_first_sync()
    assert not restore_files.exists()
    assert _left_behind(name) is services.LeftBehind.NONE


def test_an_old_database_without_an_outbox_is_read_to_its_end(restore_files: Path) -> None:
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    execute(restore_files, "DROP TABLE vault_syncchange")
    assert _left_behind(name) is services.LeftBehind.NONE


def test_a_damaged_outbox_leaves_it_unknown(restore_files: Path) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Truyện sau CANARY-PRIVATE")
    _save_test_db(restore_files)
    overwrite_pages(restore_files, "type = 'table' AND name = 'vault_syncchange'")
    assert _left_behind(name) is services.LeftBehind.UNKNOWN


def test_a_change_that_only_an_index_of_the_outbox_still_has_leaves_it_unknown(
    restore_files: Path,
) -> None:
    """A write that never reached the disk is no error: the table is a valid older page."""
    name = services.backup_now(now=NOW)
    _save_test_db(restore_files)
    with writes_lost(restore_files, "type = 'table' AND name = 'vault_syncchange'"):
        execute(
            restore_files,
            "INSERT INTO vault_syncchange (id, entity, entity_id, rev, operation, created_at) "
            "VALUES (?, 'vault.entry', ?, ?, 'upsert', ?)",
            uuid4().hex,
            uuid4().hex,
            uuid4().hex,
            NOW.isoformat(),
        )
    assert _left_behind(name) is services.LeftBehind.UNKNOWN


def test_a_damaged_bundle_number_does_not_make_a_change_a_carried_one(restore_files: Path) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Truyện sau CANARY-PRIVATE")
    _save_test_db(restore_files)
    execute(restore_files, "UPDATE vault_syncchange SET bundle = 0 WHERE sent_at IS NULL")
    assert _left_behind(name) is services.LeftBehind.SOME


def test_a_copy_that_cannot_be_asked_leaves_it_unknown_and_restores(
    restore_files: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Truyện sau CANARY-PRIVATE")
    _save_test_db(restore_files)
    real = adapters.restore_connection

    def refuse(run: Callable[..., object], sql: str, *args: object) -> object:
        if '"vault_syncchange"."rev" IN' in sql:
            raise DatabaseError("synthetic CANARY-PRIVATE")
        return run(sql, *args)

    @contextmanager
    def failing_copy(path: Path) -> Iterator[None]:
        with real(path), connections[DEFAULT_DB_ALIAS].execute_wrapper(refuse):
            yield

    monkeypatch.setattr(adapters, "restore_connection", failing_copy)
    seen: list[services.LeftBehind] = []

    def agree(choice: services.RestoreChoice) -> bool:
        seen.append(choice.left_behind)
        return True

    assert services.restore_backup(name, now=NOW, confirm=agree)

    assert seen == [services.LeftBehind.UNKNOWN]
    [said] = [record for record in caplog.records if record.name == "sync.backup"]
    assert said.levelname == "WARNING"
    assert "DatabaseError" in said.getMessage()
    assert "CANARY-PRIVATE" not in caplog.text


def test_an_old_database_that_cannot_be_opened_leaves_it_unknown_and_restores(
    restore_files: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("Truyện sau CANARY-PRIVATE")
    _save_test_db(restore_files)
    seen: list[services.LeftBehind] = []
    with ExitStack() as hold:

        class HeldAfterTheFirstLook(adapters.SqliteCopy):
            """Another program takes the old file once the restore is under way."""

            def is_intact(self, path: Path) -> bool:
                hold.enter_context(held_without_sharing(restore_files))
                return super().is_intact(path)

        def agree(choice: services.RestoreChoice) -> bool:
            seen.append(choice.left_behind)
            hold.close()
            return True

        monkeypatch.setattr(adapters, "database_copy", HeldAfterTheFirstLook())
        assert services.restore_backup(name, now=NOW, confirm=agree)

    assert seen == [services.LeftBehind.UNKNOWN]
    [said] = [record for record in caplog.records if record.name == "sync.backup"]
    assert said.levelname == "WARNING"  # not the quiet level of a file that is no database
    assert "PermissionError" in said.getMessage()
    assert "CANARY-PRIVATE" not in caplog.text
    with closing(sqlite3.connect(restore_files)) as db:
        assert db.execute("SELECT count(*) FROM vault_entry").fetchone() == (0,)
