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
from django.core.management.base import CommandError
from django.db import connection, transaction
from pytest_django.fixtures import Settings

from apps.fiction.selectors import list_fiction
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import make_fiction
from apps.people.models import PersonRole
from apps.people.selectors import get_person, list_people
from apps.people.services import update_person
from apps.people.tests.factories import make_person
from apps.sync import adapters, bundle, records, selectors, services
from apps.sync.models import (
    AppliedChange,
    Conflict,
    GiveUp,
    Machine,
    ProblemKind,
    ReceivedBundle,
    SyncProblem,
)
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
from apps.vault.models import ENTRY_ENTITY, Entry, NameLanguage, SyncChange, Tag
from shared.privacy import PrivacyMode, Sensitivity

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


def test_restore_replays_two_keep_here_resolutions_on_one_record(
    restore_files: Path, drive: Path
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    other = make_fiction("Bản khác CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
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
            assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
            vault.set_sensitivity(
                story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW
            )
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
    assert held.incoming_item()["record"]["entry"]["nsfw"] is True
    assert Entry.objects.get(pk=story.pk).rev == first_local
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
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
    with pytest.raises(CommandError, match=r"chưa xử lý được.*000003\.$"):
        call_command("restore_backup", name, "--yes", *flags, stdout=StringIO())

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
    hidden = make_fiction("CANARY-PRIVATE later hide", override=Sensitivity.PUBLIC)
    already = make_fiction("CANARY-PRIVATE already hidden", override=Sensitivity.PRIVATE)
    edited = make_fiction("CANARY-PRIVATE later edit")
    name = services.backup_now(now=NOW)
    assert services.sync_now(now=NOW).sent == 1
    early = make_fiction("CANARY-PRIVATE recovered from two")
    assert services.sync_now(now=NOW).sent == 2
    prefix = make_fiction("CANARY-PRIVATE recovered from three")
    vault.set_rating(hidden.pk, mode=PRIVATE, rating=2, now=NOW)
    prefix_rev = Entry.objects.get(pk=hidden.pk).rev
    assert services.sync_now(now=NOW).sent == 3
    vault.set_sensitivity(
        already.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
    )
    vault.set_rating(edited.pk, mode=PRIVATE, rating=4, now=NOW)
    assert services.sync_now(now=NOW).sent == 4
    fourth_rev = Entry.objects.get(pk=edited.pk).rev
    vault.set_sensitivity(
        already.pk, mode=PRIVATE, override=Sensitivity.PRIVATE, nsfw=False, now=NOW
    )
    vault.set_sensitivity(hidden.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    vault.set_rating(edited.pk, mode=PRIVATE, rating=5, now=NOW)
    assert services.sync_now(now=NOW).sent == 5
    tail_revs = dict(Entry.objects.values_list("pk", "rev"))
    _save_test_db(restore_files)

    lost = drive / "desktop-000004.age"
    sealed = lost.read_bytes()
    _load_test_db(peer_db)
    services.set_machine_name("laptop")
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
    assert "Bỏ hẳn các gói 000004\u2013000005 của máy này" in output.getvalue()
    assert "sẽ mất" in output.getvalue()
    _load_test_db(restore_files)

    receipts = ReceivedBundle.objects.filter(machine="desktop").order_by("sequence")
    assert list(receipts.values_list("sequence", flat=True)) == [1, 2, 3, 4, 5]
    given_up = receipts.filter(given_up_at__isnull=False)
    assert list(given_up.values_list("sequence", flat=True)) == [4, 5]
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
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=hidden.pk).exists()
    [change] = SyncChange.objects.filter(sent_at__isnull=True)
    here = Entry.objects.get(pk=hidden.pk)
    assert here.rating == 2
    assert (change.entity_id, change.base_rev) == (hidden.pk, prefix_rev)
    assert change.rev == here.rev != prefix_rev
    _save_test_db(restore_files)

    assert services.sync_now(now=NOW).sent == 6
    announced = bundle.read_bundle((drive / "desktop-000006.age").read_bytes(), secret=SECRET)
    assert announced.gives_up == 4
    [sent] = announced.changes
    assert (sent["id"], sent["rev"]) == (str(hidden.pk), str(change.rev))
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
        assert services.sync_now(now=NOW).sent is None
        reply_range = GiveUp.objects.get(machine="desktop")
        assert (reply_range.from_sequence, reply_range.before_sequence, reply_range.resent_in) == (
            4, 6, None,
        )  # fmt: skip

    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == int(peer_has_tail)
    assert Entry.objects.get(pk=edited.pk).rev == (
        tail_revs[edited.pk] if peer_has_tail else edited.rev
    )
    held = Conflict.objects.filter(entity_id=hidden.pk, closed_at__isnull=True)
    assert held.count() == int(peer_has_tail)
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=hidden.pk).exists()


def test_losing_a_restore_declaration_still_recovers_the_applied_tail(
    restore_files: Path, drive: Path
) -> None:
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer_db)
    story = make_fiction("Story before the backup")
    name = services.backup_now(now=NOW)
    assert services.sync_now(now=NOW).sent == 1
    vault.set_rating(story.pk, mode=PRIVATE, rating=4, now=NOW)
    tail_rev = Entry.objects.get(pk=story.pk).rev
    assert services.sync_now(now=NOW).sent == 2
    later = make_fiction("Story created in the lost tail")
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    services.set_machine_name("laptop")
    assert services.sync_now(now=NOW).applied == 3
    _save_test_db(peer_db)
    (drive / "desktop-000002.age").unlink()
    _load_test_db(restore_files)

    call_command("restore_backup", name, "--give-up", "--yes", stdout=StringIO())
    _load_test_db(restore_files)
    assert Entry.objects.get(pk=story.pk).rev == story.rev
    assert not Entry.objects.filter(pk=later.pk).exists()
    assert services.sync_now(now=NOW).sent == 4
    (drive / "desktop-000004.age").unlink()
    make_fiction("Story after the restore")
    assert services.sync_now(now=NOW).sent == 5
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 0
    services.ask_resend(machine="desktop", sequence=4, now=NOW)
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(peer_db)

    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent == 6
    declaration = bundle.read_bundle((drive / "desktop-000006.age").read_bytes(), secret=SECRET)
    assert declaration.gives_up == 2
    _save_test_db(restore_files)

    _load_test_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent == 2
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
    services.set_machine_name("laptop")
    Machine.objects.update(machine_id=LAPTOP_ID)
    assert not Entry.objects.filter(pk=held.pk).exists()
    services.pull(now=NOW)
    assert services.apply_received(now=NOW) == (2 if first_reply == "empty" else 3)
    assert Entry.objects.get(pk=held.pk).rev == held.rev


def test_a_send_back_creating_an_absent_entry_applies_the_saved_own_hide(
    restore_files: Path, drive: Path
) -> None:
    name = services.backup_now(now=NOW)
    story = make_fiction("CANARY-PRIVATE absent at the backup", override=Sensitivity.PUBLIC)
    public_record = record_now(ENTRY_ENTITY, story.pk)
    assert public_record is not None
    assert services.sync_now(now=NOW).sent == 1
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PRIVATE, nsfw=False, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)
    (drive / "desktop-000001.age").unlink()

    assert services.restore_backup_giving_up(name, now=NOW)
    _load_test_db(restore_files)
    assert not Entry.objects.filter(pk=story.pk).exists()
    weak = ReceivedBundle.objects.get(machine="desktop", sequence=2)
    strict = ReceivedBundle.objects.get(machine="desktop", sequence=3)
    assert weak.pending_hides == {str(story.pk): False}
    assert strict.pending_hides == {str(story.pk): True}
    assert services.sync_now(now=NOW).sent == 4
    peer_rev = uuid4()
    send_back = item(
        ENTRY_ENTITY, story.pk, base=None, rev=peer_rev,
        record=with_rev(public_record, peer_rev), earlier=(story.rev,),
    )  # fmt: skip

    deliver(drive, [send_back])
    assert services.apply_received(now=NOW) == 1

    public = list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk)
    assert not public.exists()
    weak.refresh_from_db()
    strict.refresh_from_db()
    assert weak.pending_hides == strict.pending_hides == {}

    # The peer still starts from its public revision when it edits again.
    later_rev = uuid4()
    public_record["entry"]["rating"] = 4
    later = item(ENTRY_ENTITY, story.pk, base=peer_rev, rev=later_rev,
                 record=with_rev(public_record, later_rev))  # fmt: skip
    deliver(drive, [later])
    assert services.apply_received(now=NOW) == 1

    assert not public.exists()
    here = Entry.objects.get(pk=story.pk)
    assert here.nsfw
    assert here.rev != peer_rev
    [hide] = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    assert (hide.base_rev, hide.rev) == (peer_rev, here.rev)
    assert services.push(now=NOW) == 5
    [sent] = bundle.read_bundle((drive / "desktop-000005.age").read_bytes(), secret=SECRET).changes
    assert sent["rev"] == str(hide.rev)
    assert sent["record"]["entry"]["nsfw"] is True


def test_own_restore_public_edit_cannot_drop_a_waiting_hide_on_the_peer(
    restore_files: Path,
    drive: Path,
) -> None:
    laptop_start = restore_files.with_name("laptop-start.sqlite3")
    desktop_db = restore_files.with_name("desktop.sqlite3")
    _save_test_db(laptop_start)
    story = make_fiction("CANARY-PRIVATE taken hide", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    _save_test_db(desktop_db)

    _load_test_db(laptop_start)
    services.set_machine_name("laptop")
    for number in range(1, 4):
        make_fiction(f"CANARY-PRIVATE laptop history {number}")
        assert services.sync_now(now=NOW).sent == number
    vault.set_rating(story.pk, mode=PRIVATE, rating=3, now=NOW)
    backup_rev = Entry.objects.get(pk=story.pk).rev
    name = services.backup_now(now=NOW)
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 4
    _save_test_db(restore_files)

    _load_test_db(desktop_db)
    assert services.pull(now=NOW) == 4
    third = drive / "laptop-000003.age"
    delayed = third.read_bytes()
    third.unlink()
    assert services.apply_received(now=NOW) == 2
    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=4)
    assert waiting.applied_at is None
    assert waiting.pending_hides == {str(story.pk): True}
    _save_test_db(desktop_db)
    third.write_bytes(delayed)
    (drive / "laptop-000004.age").unlink()

    _load_test_db(restore_files)
    assert services.restore_backup_giving_up(name, now=NOW)
    _load_test_db(restore_files)
    assert services.sync_now(now=NOW).sent == 5
    replacement = bundle.read_bundle((drive / "laptop-000005.age").read_bytes(), secret=SECRET)
    assert replacement.gives_up == 4
    [public_edit] = replacement.changes
    assert public_edit["rev"] == str(backup_rev)
    assert public_edit["record"]["entry"]["nsfw"] is False

    _load_test_db(desktop_db)
    assert services.pull(now=NOW) == 1
    assert services.apply_received(now=NOW) == 2

    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    here = Entry.objects.get(pk=story.pk)
    assert (here.rating, here.nsfw) == (3, True)
    [hide] = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    assert (hide.base_rev, hide.rev) == (backup_rev, here.rev)
    assert not Conflict.objects.filter(entity_id=story.pk, closed_at__isnull=True).exists()


def test_own_restore_records_a_hide_despite_a_provisional_conflict_stamp(
    restore_files: Path, drive: Path,
) -> None:  # fmt: skip
    story = make_fiction("CANARY-PRIVATE restored hide", override=Sensitivity.PUBLIC)
    other = make_fiction("CANARY-PRIVATE name holder")
    blocking = vault.add_name(
        other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
        primary=False, now=NOW,
    )  # fmt: skip
    public_record = record_now(ENTRY_ENTITY, story.pk)
    assert public_record is not None
    public_record["children"]["vault.entryname"][0]["id"] = blocking.pk
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    make_fiction("CANARY-PRIVATE lost change")
    assert services.sync_now(now=NOW).sent == 2
    vault.set_sensitivity(story.pk, mode=PRIVATE, override=Sensitivity.PRIVATE, nsfw=False, now=NOW)
    assert services.sync_now(now=NOW).sent == 3
    _save_test_db(restore_files)

    (drive / "desktop-000002.age").unlink()
    peer_rev = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=peer_rev,
                         record=with_rev(public_record, peer_rev))])  # fmt: skip
    call_command("restore_backup", name, "--give-up", "--yes", stdout=StringIO())
    _load_test_db(restore_files)
    held = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert held.incoming_item()["rev"] == str(peer_rev)

    vault.remove_name(blocking.pk, mode=PRIVATE, now=NOW)
    services.apply_received(now=NOW)

    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    [hide] = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    assert (hide.base_rev, hide.rev) == (story.rev, Entry.objects.get(pk=story.pk).rev)
    assert services.push(now=NOW) == 4
    sent = bundle.read_bundle((drive / "desktop-000004.age").read_bytes(), secret=SECRET)
    [sent_hide] = [row for row in sent.changes if row["id"] == str(story.pk)]
    assert sent_hide["record"]["entry"]["sensitivity_override"] == Sensitivity.PRIVATE


def test_own_restore_records_a_hide_when_a_public_files_trial_write_clashes(
    restore_files: Path, drive: Path,
) -> None:  # fmt: skip
    story = make_fiction("CANARY-PRIVATE public own file", override=Sensitivity.PUBLIC)
    other = make_fiction("CANARY-PRIVATE name holder")
    blocking = vault.add_name(
        other.pk, mode=PRIVATE, text="CANARY-PRIVATE collision", language=NameLanguage.EN,
        primary=False, now=NOW,
    )  # fmt: skip
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    vault.remove_name(blocking.pk, mode=PRIVATE, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    _save_test_db(restore_files)

    public_record = record_now(ENTRY_ENTITY, story.pk)
    assert public_record is not None
    public_record["children"]["vault.entryname"][0]["id"] = blocking.pk
    later_rev = uuid4()
    _write_own(drive, 3, item(ENTRY_ENTITY, story.pk, base=story.rev, rev=later_rev,
                             record=with_rev(public_record, later_rev)))  # fmt: skip
    (drive / "desktop-000002.age").unlink()

    assert services.restore_backup_giving_up(name, now=NOW)
    _load_test_db(restore_files)
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    here = Entry.objects.get(pk=story.pk)
    assert here.sensitivity_override == Sensitivity.PRIVATE
    [hide] = SyncChange.objects.filter(entity_id=story.pk, sent_at__isnull=True)
    assert (hide.base_rev, hide.rev) == (story.rev, here.rev)
    assert here.rev != story.rev


def test_own_restore_hides_the_new_me_when_the_backup_still_has_the_old_me(
    restore_files: Path, drive: Path
) -> None:
    old_me = make_person("CANARY-PRIVATE previous me", role=PersonRole.ME)
    new_me = make_person("CANARY-PRIVATE creator before the switch", role=PersonRole.CREATOR)
    public = list_people(mode=PrivacyMode.PUBLIC).filter(pk=new_me.pk)
    assert public.exists()
    assert services.sync_now(now=NOW).sent == 1
    for number in range(2, 4):
        make_fiction(f"CANARY-PRIVATE restored prefix {number}")
        assert services.sync_now(now=NOW).sent == number
    name = services.backup_now(now=NOW)
    make_fiction("CANARY-PRIVATE lost before the switch")
    assert services.sync_now(now=NOW).sent == 4
    update_person(old_me.pk, mode=PRIVATE, now=NOW, changes={"role": PersonRole.ACQUAINTANCE})
    moved = update_person(new_me.pk, mode=PRIVATE, now=NOW, changes={"role": PersonRole.ME})
    assert moved.sensitivity_override is None
    assert not moved.nsfw
    assert services.sync_now(now=NOW).sent == 5
    _save_test_db(restore_files)
    (drive / "desktop-000004.age").unlink()

    call_command("restore_backup", name, "--give-up", "--yes", stdout=StringIO())
    _load_test_db(restore_files)

    assert get_person(old_me.pk, mode=PRIVATE).role == PersonRole.ME
    restored = get_person(new_me.pk, mode=PRIVATE)
    assert restored.role == PersonRole.CREATOR
    assert not public.exists()
    assert restored.sensitivity_override == Sensitivity.PRIVATE
    [hide] = SyncChange.objects.filter(sent_at__isnull=True)
    assert (hide.entity_id, hide.base_rev, hide.rev) == (new_me.pk, new_me.rev, restored.rev)
    assert restored.rev != new_me.rev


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
    # The timer's supplied timestamp can predate edits captured by the push.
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
    assert set(SyncChange.objects.values_list("bundle", flat=True)) == {2}
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert services.sync_now(now=NOW).sent is None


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

    assert result.sent == 3
    assert Entry.objects.get(pk=story.pk).rev == local.rev
    local_change.refresh_from_db()
    assert local_change.sent_at is not None
    conflict = Conflict.objects.get(entity_id=story.pk, closed_at__isnull=True)
    assert conflict.incoming_item()["rev"] == str(older.rev)


def test_push_sends_a_local_hide_even_with_an_open_own_conflict(
    restore_files: Path,
    drive: Path,
) -> None:
    blank = restore_files.with_name("blank.sqlite3")
    _save_test_db(blank)
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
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
    services.set_machine_name("laptop")
    Machine.objects.update(machine_id=LAPTOP_ID)
    services.sync_now(now=NOW)
    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    peer = restore_files.with_name("peer.sqlite3")
    _save_test_db(peer)
    _load_test_db(restore_files)

    hidden = vault.set_sensitivity(
        story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW
    )
    sent = services.sync_now(now=NOW).sent

    assert sent is not None
    opened = bundle.read_bundle((drive / bundle.bundle_file_name("desktop", sent)).read_bytes(),
                                secret=SECRET)  # fmt: skip
    assert [row["rev"] for row in opened.changes] == [str(hidden.rev)]
    _load_test_db(peer)
    services.sync_now(now=NOW)
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()


def test_crash_written_own_bundle_is_stale_after_a_further_local_edit(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    stale = vault.set_sensitivity(
        story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW
    )
    stamp = SyncChange.objects.get(entity_id=story.pk, rev=stale.rev).pk.time
    _, changes = records.unsent_items()
    written = datetime.fromtimestamp(stamp / 1000, UTC)
    data = bundle.make_bundle(changes, machine="desktop", sequence=2, now=written, secret=SECRET)
    (drive / "desktop-000002.age").write_bytes(data)
    latest = vault.set_sensitivity(
        story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
    )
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


def test_restore_honors_a_peer_hide_when_the_file_disappears_after_receipt(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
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

    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=1)
    assert waiting.applied_at is None
    assert waiting.pending_hides == {str(public.pk): True}
    assert SyncProblem.objects.filter(
        machine="laptop", sequence=1, kind=ProblemKind.CANNOT_APPLY
    ).exists()
    assert Entry.objects.get(pk=public.pk).nsfw
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=public.pk).exists()


def test_peer_hide_survives_a_restart_and_a_file_lost_before_apply(
    restore_files: Path, drive: Path
) -> None:
    story = make_fiction("Mục sẽ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    record = record_now(ENTRY_ENTITY, story.pk)
    assert record is not None
    record["entry"]["nsfw"] = True
    rev = uuid4()
    deliver(drive, [item(ENTRY_ENTITY, story.pk, base=story.rev, rev=rev,
                         record=with_rev(record, rev))])  # fmt: skip
    assert ReceivedBundle.objects.get(machine="laptop", sequence=1).applied_at is None
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()

    # Pull has returned with no apply; the next sync opens a fresh session.
    (drive / bundle.bundle_file_name("laptop", 1)).unlink()
    assert services.sync_now(now=NOW).applied == 0

    waiting = ReceivedBundle.objects.get(machine="laptop", sequence=1)
    assert waiting.applied_at is None
    assert SyncProblem.objects.filter(
        machine="laptop", sequence=1, kind=ProblemKind.CANNOT_APPLY
    ).exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert waiting.pending_hides == {str(story.pk): True}
    with pytest.raises(vault.UnhideWaitsForHide):
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
        )


def test_peer_bundles_apply_after_a_sibling_is_skipped_but_its_hide_kept(
    restore_files: Path, drive: Path
) -> None:
    public = make_fiction("Mục sẽ ẩn CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW).sent == 1
    record = record_now(ENTRY_ENTITY, public.pk)
    assert record is not None
    own_rev, peer_rev = uuid4(), uuid4()
    _write_own(drive, 2, item(ENTRY_ENTITY, public.pk, base=uuid4(), rev=own_rev,
                            record=with_rev(record, own_rev)))  # fmt: skip
    assert services.sync_now(now=NOW).applied == 1
    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=public.pk).exists()
    conflict = Conflict.objects.get(entity_id=public.pk, machine="desktop", closed_at__isnull=True)

    record["entry"]["nsfw"] = True
    sibling = item(ENTRY_ENTITY, public.pk, base=uuid4(), rev=peer_rev,
                   record=with_rev(record, peer_rev))  # fmt: skip
    data = bundle.make_bundle([sibling], machine="laptop", sequence=1, now=NOW, secret=SECRET)
    (drive / bundle.bundle_file_name("laptop", 1)).write_bytes(data)
    # The manual receipt leaves the hide for the skipped conflict path to enforce.
    ReceivedBundle.objects.create(machine="laptop", sequence=1, received_at=NOW)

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
    assert Entry.objects.get(pk=public.pk).rev == public.rev
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=public.pk).exists()
    assert Entry.objects.get(pk=other.pk).rev == third_rev
    assert ReceivedBundle.objects.filter(machine="laptop", applied_at__isnull=False).count() == 3
    assert not SyncProblem.objects.filter(machine="laptop").exists()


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


def test_restore_keeps_an_own_pending_revision_without_blocking_the_peer(
    restore_files: Path,
    drive: Path,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PUBLIC)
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
    services.keep_here(conflict.pk, mode=PRIVATE, seen=services.Seen(here=own_edit.rev, there=peer),
                       now=NOW)  # fmt: skip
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
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert Entry.objects.get(pk=second.pk).rev == second.rev
    assert ReceivedBundle.objects.filter(machine="laptop", applied_at__isnull=False).count() == 2
    assert not SyncProblem.objects.filter(machine="laptop").exists()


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
    # Exercise normal sync after restoring the snapshot in the test database.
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
