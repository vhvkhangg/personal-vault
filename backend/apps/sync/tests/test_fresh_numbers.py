"""Fresh bundle numbers after a restore and long give-up ranges (pre9-10)."""

from __future__ import annotations

import gzip
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from pytest_django.fixtures import Settings

from apps.fiction.selectors import list_fiction
from apps.fiction.services import update_fiction
from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import (
    Conflict,
    GiveUp,
    Machine,
    OutgoingBundle,
    ReceivedBundle,
    SeenBundle,
    SyncProblem,
)
from apps.sync.services import transfer
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import (
    LAPTOP_ID,
    NOW,
    PRIVATE,
    SECRET,
    deliver,
    forget,
    fresh_from,
    fresh_sequence,
    item,
    record_now,
    with_rev,
)
from apps.vault import internal
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db(transaction=True)

PUBLIC = PrivacyMode.PUBLIC


@pytest.fixture
def restore_files(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    settings.APP_PORT = 0
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return data_dir / "vault.sqlite3"


def _save_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as out:
        connection.ensure_connection()
        assert connection.connection is not None
        connection.connection.backup(out)


def _load_db(path: Path) -> None:
    with closing(sqlite3.connect(path)) as restored:
        connection.ensure_connection()
        assert connection.connection is not None
        restored.backup(connection.connection)


def _lose_live_db(live_path: Path, empty_db: Path) -> None:
    live_path.write_bytes(empty_db.read_bytes())
    with closing(sqlite3.connect(live_path)) as db, db:
        db.execute("UPDATE sync_machine SET machine_id = ?", [uuid4().hex])


def _synced_snapshot() -> dict[str, list[dict[str, Any]]]:
    synced: dict[str, list[dict[str, Any]]] = {}
    for model in internal.synced_models():
        columns = [f.attname for f in model._meta.local_concrete_fields]
        pk = model._meta.pk.attname
        synced[model._meta.label_lower] = list(model._base_manager.order_by(pk).values(*columns))
    return synced


def _read_bundle(drive: Path, machine: str, sequence: int) -> bundle.Bundle:
    path = drive / bundle.bundle_file_name(machine, sequence)
    return bundle.read_bundle(path.read_bytes(), secret=SECRET)


def _write_bundle(
    drive: Path,
    machine: str,
    sequence: int,
    *items: dict[str, Any],
    gives_up: int | None = None,
    asks: dict[str, int] | None = None,
    now: datetime = NOW,
) -> Path:
    drive.mkdir(parents=True, exist_ok=True)
    path = drive / bundle.bundle_file_name(machine, sequence)
    path.write_bytes(
        bundle.make_bundle(
            items,
            machine=machine,
            sequence=sequence,
            now=now,
            secret=SECRET,
            gives_up=gives_up,
            asks=asks,
        )
    )
    return path


def _setup_laptop(peer_db: Path) -> None:
    _load_db(peer_db)
    services.set_machine_name("laptop")
    Machine.objects.update(machine_id=LAPTOP_ID)
    _save_db(peer_db)


def _push_four_and_backup(
    restore_files: Path,
) -> tuple[Entry, str, Path, Path]:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    story = make_fiction("Truyện gốc CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    day_before = NOW - timedelta(days=1)
    assert services.sync_now(now=day_before - timedelta(hours=1)).sent == 1
    for number in range(2, 5):
        make_fiction(f"Truyện {number} CANARY-PRIVATE")
        assert services.sync_now(now=day_before - timedelta(minutes=60 - number)).sent == number
    backup_four = services.backup_now(now=day_before)
    return story, backup_four, empty_db, peer_db


def test_restore_without_five_uses_fresh_number_and_laptop_sends_five_back(
    restore_files: Path, drive: Path
) -> None:
    story, backup_four, empty_db, peer_db = _push_four_and_backup(restore_files)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 9})
    story_five = make_fiction("Truyện gói năm CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 5
    _save_db(restore_files)

    # Laptop applies bundles 1..5.
    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 5
    expected_snapshot = _synced_snapshot()
    _save_db(peer_db)

    # Desktop's Drive folder has not downloaded bundle 5 yet when desktop restores backup 4.
    file_five = drive / bundle.bundle_file_name("desktop", 5)
    file_five.unlink()
    _lose_live_db(restore_files, empty_db)

    assert services.restore_backup(backup_four, now=NOW)
    _load_db(restore_files)
    assert Machine.objects.get().sequence == 4
    assert Machine.objects.get().fresh_from == fresh_from(NOW, known=4)

    fresh_seq = fresh_sequence(NOW, known=4)
    assert services.sync_now(now=NOW).sent == fresh_seq
    fresh_bundle = _read_bundle(drive, "desktop", fresh_seq)
    assert (fresh_bundle.gives_up, fresh_bundle.changes) == (5, [])
    _save_db(restore_files)

    # Laptop receives desktop's fresh bundle, applies it, and sends back what bundle 5 held.
    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent == 1
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()
    _save_db(peer_db)

    # Desktop pulls laptop's send-back: both machines match with nothing open.
    _load_db(restore_files)
    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.filter(pk=story_five.pk).exists()
    assert _synced_snapshot() == expected_snapshot
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


def test_laptop_receiving_five_and_fresh_bundle_in_one_pull_applies_and_sends_back(
    restore_files: Path, drive: Path
) -> None:
    story, backup_four, empty_db, peer_db = _push_four_and_backup(restore_files)
    _save_db(restore_files)

    # Laptop applies 1..4 only.
    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 4
    _save_db(peer_db)

    # Desktop writes bundle 5, then restores backup 4 without seeing 5 and pushes fresh bundle.
    _load_db(restore_files)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 11})
    story_five = make_fiction("Truyện gửi trong gói năm CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 5
    expected_snapshot = _synced_snapshot()
    file_five = drive / bundle.bundle_file_name("desktop", 5)
    five_bytes = file_five.read_bytes()
    file_five.unlink()

    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=NOW)
    _load_db(restore_files)
    fresh_seq = fresh_sequence(NOW, known=4)
    assert services.sync_now(now=NOW).sent == fresh_seq
    _save_db(restore_files)

    # Laptop sees both 5 and the fresh bundle in a single pull.
    file_five.write_bytes(five_bytes)
    _load_db(peer_db)
    services.sync_now(now=NOW)
    receipt_five = ReceivedBundle.objects.get(machine="desktop", sequence=5)
    assert receipt_five.applied_at is not None
    assert receipt_five.given_up_at is None
    assert _synced_snapshot() == expected_snapshot
    assert services.sync_now(now=NOW).sent == 1
    _save_db(peer_db)

    _load_db(restore_files)
    assert services.sync_now(now=NOW).applied == 1
    assert Entry.objects.filter(pk=story_five.pk).exists()
    assert _synced_snapshot() == expected_snapshot
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


def test_laptop_gives_up_unapplicable_five_when_fresh_bundle_arrives_in_one_pull(
    restore_files: Path, drive: Path
) -> None:
    deliver(drive, [], [], [], [])
    assert services.apply_received(now=NOW) == 4

    fresh_seq = fresh_sequence(NOW, known=4)
    _write_bundle(drive, "laptop", 5, {})  # invalid item: cannot apply
    _write_bundle(drive, "laptop", fresh_seq, gives_up=5)

    services.sync_now(now=NOW)

    receipt_five = ReceivedBundle.objects.get(machine="laptop", sequence=5)
    assert receipt_five.given_up_at == NOW
    assert receipt_five.applied_at == NOW
    assert ReceivedBundle.objects.get(machine="laptop", sequence=fresh_seq).applied_at == NOW
    assert not SyncProblem.objects.exists()
    assert services.sync_now(now=NOW).sent is None


@pytest.mark.parametrize("origin", ["created", "unhidden"])
@pytest.mark.parametrize("hide_in", ["fresh", "later"])
@pytest.mark.parametrize("how", ["nsfw", "private", "delete"])
def test_entry_public_in_five_and_hidden_in_fresh_or_later_bundle_is_never_visible_in_public(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
    hide_in: str,
    how: str,
) -> None:
    story = make_fiction(
        "Truyện ẩn khi nhận cùng lượt CANARY-PRIVATE",
        override=Sensitivity.PRIVATE if origin == "unhidden" else Sensitivity.PUBLIC,
    )
    if origin == "unhidden":
        base_rev = story.rev
        assert services.push(now=NOW) == 1
        public_record = record_now(ENTRY_ENTITY, story.pk)
        assert public_record is not None
        public_record["entry"]["sensitivity_override"] = Sensitivity.PUBLIC
        five_rev = new_id()
        five_item = item(
            ENTRY_ENTITY,
            story.pk,
            base=base_rev,
            rev=five_rev,
            record=with_rev(public_record, five_rev),
        )
        hide_base = base_rev if hide_in == "later" else five_rev
    else:
        public_record = record_now(ENTRY_ENTITY, story.pk)
        assert public_record is not None
        five_rev = story.rev
        five_item = item(ENTRY_ENTITY, story.pk, base=None, rev=five_rev, record=public_record)
        hide_base = five_rev
        forget(story.pk)

    if how == "delete":
        hide_item = item(
            ENTRY_ENTITY,
            story.pk,
            base=hide_base,
            rev=new_id(),
            record=None,
            operation="tombstone",
        )
    else:
        hidden_record = (
            record_now(ENTRY_ENTITY, story.pk) if origin == "unhidden" else public_record
        )
        assert hidden_record is not None
        hidden_copy = dict(hidden_record, entry=dict(hidden_record["entry"]))
        if how == "nsfw":
            hidden_copy["entry"]["nsfw"] = True
        else:
            hidden_copy["entry"]["sensitivity_override"] = Sensitivity.PRIVATE
        hide_rev = new_id()
        hide_item = item(
            ENTRY_ENTITY,
            story.pk,
            base=hide_base,
            rev=hide_rev,
            record=with_rev(hidden_copy, hide_rev),
        )

    deliver(drive, [], [], [], [])
    assert services.apply_received(now=NOW) == 4
    fresh_seq = fresh_sequence(NOW, known=4)
    _write_bundle(drive, "laptop", 5, five_item)
    if hide_in == "fresh":
        _write_bundle(drive, "laptop", fresh_seq, hide_item, gives_up=5)
    else:
        _write_bundle(drive, "laptop", fresh_seq, gives_up=5)
        _write_bundle(drive, "laptop", fresh_seq + 1, hide_item)

    visible_on_commit: list[bool] = []

    class ObserveCommit(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            if name == "laptop-000005.age" and connection.in_atomic_block:
                transaction.on_commit(
                    lambda: visible_on_commit.append(
                        vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
                    )
                )
            return super().read(name)

    monkeypatch.setattr(adapters, "sync_folder", lambda: ObserveCommit(drive))
    services.sync_now(now=NOW)

    assert visible_on_commit == [False]
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert not SyncProblem.objects.exists()
    if how == "delete" and origin == "created":
        assert not Entry.objects.filter(pk=story.pk).exists()
    elif how != "delete":
        assert Entry.objects.filter(pk=story.pk).exists()


def test_file_five_showing_up_before_push_is_received_and_after_push_is_ignored(
    restore_files: Path, drive: Path
) -> None:
    story, backup_four, empty_db, peer_db = _push_four_and_backup(restore_files)
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 5})
    assert services.sync_now(now=NOW).sent == 5
    file_five = drive / bundle.bundle_file_name("desktop", 5)
    five_bytes = file_five.read_bytes()

    # Laptop applies 1..5 and edits the same story.
    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 5
    laptop_edited = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 12})
    assert services.sync_now(now=NOW).sent == 1
    _save_db(peer_db)

    # Restore backup 4 while file 5 is absent from desktop's folder.
    file_five.unlink()
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=NOW)
    _load_db(restore_files)
    restored_state = restore_files.with_name("restored-four.sqlite3")
    _save_db(restored_state)

    # Case 1: file 5 shows up BEFORE desktop's next push.
    file_five.write_bytes(five_bytes)
    fresh_seq = fresh_sequence(NOW, known=5)
    result = services.sync_now(now=NOW)
    assert result.sent == fresh_seq
    assert ReceivedBundle.objects.filter(
        machine="desktop", sequence=5, applied_at__isnull=False
    ).exists()
    assert _read_bundle(drive, "desktop", fresh_seq).gives_up == 6
    assert Entry.objects.get(pk=story.pk).rev == laptop_edited.rev
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()

    # Case 2: file 5 shows up AFTER desktop's push -> ignored.
    (drive / bundle.bundle_file_name("desktop", fresh_seq)).unlink()
    file_five.unlink()
    _load_db(restored_state)
    assert services.sync_now(now=NOW).sent == fresh_seq
    assert _read_bundle(drive, "desktop", fresh_seq).gives_up == 5
    file_five.write_bytes(five_bytes)
    later = services.sync_now(now=NOW)
    assert (later.sent, later.received, later.applied) == (None, 0, 0)
    assert not ReceivedBundle.objects.filter(machine="desktop", sequence=5).exists()


def test_two_restores_of_old_backup_seconds_apart_keep_distinct_numbers_and_laptop_applies_all(
    restore_files: Path, drive: Path
) -> None:
    _, backup_four, empty_db, peer_db = _push_four_and_backup(restore_files)
    story_five = make_fiction("Truyện gói năm CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 5
    file_five = drive / bundle.bundle_file_name("desktop", 5)
    five_bytes = file_five.read_bytes()

    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 5
    _save_db(peer_db)

    # First restore at t1 without bundle 5 in folder; two pushes follow.
    t1 = NOW
    file_five.unlink()
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=t1)
    _load_db(restore_files)
    story_a = make_fiction("Truyện sau khôi phục 1a CANARY-PRIVATE")
    seq_a = services.sync_now(now=t1).sent
    story_b = make_fiction("Truyện sau khôi phục 1b CANARY-PRIVATE")
    seq_b = services.sync_now(now=t1).sent
    assert seq_a is not None
    assert seq_b is not None
    assert seq_b == seq_a + 1

    # Hide 5, seq_a and seq_b from desktop's folder; restore backup 4 again seconds later.
    saved_first = {
        seq: (drive / bundle.bundle_file_name("desktop", seq)).read_bytes()
        for seq in (seq_a, seq_b)
    }
    for seq in (seq_a, seq_b):
        (drive / bundle.bundle_file_name("desktop", seq)).unlink()

    t2 = t1 + timedelta(seconds=5)
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=t2)
    _load_db(restore_files)
    story_c = make_fiction("Truyện sau khôi phục 2 CANARY-PRIVATE")
    seq_c = services.sync_now(now=t2).sent
    assert seq_c is not None
    assert len({5, seq_a, seq_b, seq_c}) == 4

    # Restore all files into the shared folder: laptop applies every single one.
    file_five.write_bytes(five_bytes)
    for seq, data in saved_first.items():
        (drive / bundle.bundle_file_name("desktop", seq)).write_bytes(data)
    _load_db(peer_db)
    services.sync_now(now=t2)
    assert {story_five.pk, story_a.pk, story_b.pk, story_c.pk} <= set(
        Entry.objects.values_list("pk", flat=True)
    )
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


def test_repeated_and_older_restores_lose_nothing_while_real_losses_still_report(
    restore_files: Path, drive: Path
) -> None:
    make_fiction("Truyện một CANARY-PRIVATE")
    two_days_ago = NOW - timedelta(days=2)
    yesterday = NOW - timedelta(days=1)
    assert services.sync_now(now=two_days_ago - timedelta(hours=1)).sent == 1
    make_fiction("Truyện hai CANARY-PRIVATE")
    assert services.sync_now(now=two_days_ago - timedelta(minutes=30)).sent == 2
    backup_two = services.backup_now(now=two_days_ago)
    make_fiction("Truyện ba CANARY-PRIVATE")
    assert services.sync_now(now=yesterday - timedelta(hours=1)).sent == 3
    make_fiction("Truyện bốn CANARY-PRIVATE")
    assert services.sync_now(now=yesterday - timedelta(minutes=30)).sent == 4
    backup_four = services.backup_now(now=yesterday)
    _save_db(restore_files)

    # Two restores in a row without a push between: nothing lost.
    assert services.restore_backup(backup_four, now=NOW)
    assert services.restore_backup(backup_four, now=NOW + timedelta(seconds=5))
    _load_db(restore_files)
    assert Machine.objects.get().sequence == 4
    assert Machine.objects.get().fresh_from == fresh_from(NOW + timedelta(seconds=5), known=4)

    # Push fresh bundle (gives_up=5) and a following edit.
    story_after = make_fiction("Truyện sau khôi phục CANARY-PRIVATE")
    fresh_seq = services.sync_now(now=NOW + timedelta(seconds=5)).sent
    assert fresh_seq == fresh_sequence(NOW + timedelta(seconds=5), known=4)
    story_next = make_fiction("Truyện kế tiếp CANARY-PRIVATE")
    assert services.sync_now(now=NOW + timedelta(seconds=6)).sent == fresh_seq + 1
    _save_db(restore_files)

    # Restoring a backup OLDER than the first restore replays across the declared jump cleanly.
    assert services.restore_backup(backup_two, now=NOW + timedelta(seconds=10))
    _load_db(restore_files)
    assert {story_after.pk, story_next.pk} <= set(Entry.objects.values_list("pk", flat=True))
    _save_db(restore_files)

    # An unreadable file inside the declared range right before fresh_seq is not lost either.
    damaged_five = drive / bundle.bundle_file_name("desktop", 5)
    damaged_five.write_bytes(b"damaged bundle 5")
    assert services.restore_backup(backup_two, now=NOW + timedelta(seconds=15))
    damaged_five.unlink()

    # A readable file after a missing one inside the declared range IS reported as lost.
    _write_bundle(drive, "desktop", 6)
    with pytest.raises(services.BackupError, match="000005"):
        services.restore_backup(backup_two, now=NOW + timedelta(seconds=20))
    (drive / bundle.bundle_file_name("desktop", 6)).unlink()

    # A real loss outside a declared range is still reported.
    file_three = drive / bundle.bundle_file_name("desktop", 3)
    three_bytes = file_three.read_bytes()
    file_three.unlink()
    with pytest.raises(services.BackupError, match="000003"):
        services.restore_backup(backup_two, now=NOW + timedelta(seconds=25))
    file_three.write_bytes(three_bytes)


def test_ordinary_restore_sends_empty_fresh_bundle_and_later_edit_reaches_laptop(
    restore_files: Path, drive: Path
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    story = make_fiction("Truyện bình thường CANARY-PRIVATE")
    assert services.sync_now(now=NOW - timedelta(minutes=5)).sent == 1
    backup_one = services.backup_now(now=NOW - timedelta(minutes=1))
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    _save_db(peer_db)

    assert services.restore_backup(backup_one, now=NOW)
    _load_db(restore_files)
    fresh_seq = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == fresh_seq
    sent = _read_bundle(drive, "desktop", fresh_seq)
    assert (sent.gives_up, sent.changes, sent.asks) == (2, [], {})
    assert not selectors.machine_status(mode=PRIVATE).problems
    assert not Conflict.objects.exists()
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent is None  # nothing sent back
    status = selectors.machine_status(mode=PRIVATE)
    assert not status.problems
    assert not Conflict.objects.exists()
    assert status.others[0].given_up == 0
    _save_db(peer_db)

    # An edit made after the restore reaches the laptop under the next sequence number.
    _load_db(restore_files)
    edited = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 42})
    assert services.sync_now(now=NOW + timedelta(seconds=1)).sent == fresh_seq + 1
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW + timedelta(seconds=1)).applied == 1
    assert Entry.objects.get(pk=story.pk).rev == edited.rev
    assert not Conflict.objects.exists()
    assert not SyncProblem.objects.exists()


def test_give_up_five_and_ask_from_six_after_replaying_declaration(
    restore_files: Path, drive: Path
) -> None:
    _, backup_four, _, _ = _push_four_and_backup(restore_files)
    make_fiction("Truyện gói năm bị mất CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 5
    _save_db(restore_files)
    (drive / bundle.bundle_file_name("desktop", 5)).unlink()

    # --give-up with 5 lost: first push declares gives_up=5 at a fresh number.
    assert services.restore_backup_giving_up(backup_four, now=NOW)
    _load_db(restore_files)
    fresh_one = fresh_sequence(NOW, known=5)
    assert services.sync_now(now=NOW).sent == fresh_one
    assert _read_bundle(drive, "desktop", fresh_one).gives_up == 5
    make_fiction("Truyện sau khôi phục CANARY-PRIVATE")
    assert services.sync_now(now=NOW + timedelta(seconds=1)).sent == fresh_one + 1
    _save_db(restore_files)

    # Restore backup 4 again: replays fresh_one ("from 5") and fresh_one + 1.
    t2 = NOW + timedelta(seconds=10)
    assert services.restore_backup(backup_four, now=t2)
    _load_db(restore_files)
    assert GiveUp.objects.filter(
        machine="desktop",
        from_sequence=5,
        before_sequence=fresh_one,
        declared_in=fresh_one,
    ).exists()

    # An ask from 6 declares from 5, both before and after the post-restore fresh push.
    replayed_state = restore_files.with_name("replayed.sqlite3")
    _save_db(replayed_state)

    deliver(drive, [], asks={"desktop": 6}, now=t2)
    fresh_two = fresh_sequence(t2, known=fresh_one + 1)
    assert services.sync_now(now=t2).sent == fresh_two
    assert _read_bundle(drive, "desktop", fresh_two).gives_up == 5

    # Also after the post-restore fresh push has already gone out.
    (drive / bundle.bundle_file_name("desktop", fresh_two)).unlink()
    (drive / bundle.bundle_file_name("laptop", 1)).unlink()
    _load_db(replayed_state)
    assert services.sync_now(now=t2).sent == fresh_two
    assert _read_bundle(drive, "desktop", fresh_two).gives_up == fresh_one + 2
    deliver(drive, [], asks={"desktop": 6}, now=t2)
    assert services.sync_now(now=t2).sent == fresh_two + 1
    assert _read_bundle(drive, "desktop", fresh_two + 1).gives_up == 5


def test_backup_with_absent_waiting_bundle_resends_under_fresh_number(
    restore_files: Path, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    story = make_fiction("Truyện đang chờ gửi CANARY-PRIVATE")

    class RefuseBundleOne(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            if name == "desktop-000001.age":
                raise OSError("offline before bundle 1")
            super().write_new(name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: RefuseBundleOne(drive))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=NOW)

    newest = services.list_backups()[0].name
    assert not (drive / "desktop-000001.age").exists()

    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(newest, now=NOW)
    _load_db(restore_files)
    assert not OutgoingBundle.objects.exists()

    fresh_seq = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == fresh_seq
    assert not OutgoingBundle.objects.exists()
    assert not (drive / "desktop-000001.age").exists()
    fresh_bundle = _read_bundle(drive, "desktop", fresh_seq)
    assert fresh_bundle.gives_up == 1
    assert {row["id"] for row in fresh_bundle.changes} == {str(story.pk)}

    # Following edit uses fresh_seq + 1; laptop applies all.
    edited = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 7})
    assert services.sync_now(now=NOW + timedelta(seconds=1)).sent == fresh_seq + 1
    expected_synced = _synced_snapshot()

    _load_db(peer_db)
    services.sync_now(now=NOW + timedelta(seconds=1))
    assert Entry.objects.get(pk=story.pk).rev == edited.rev
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.exists()
    assert not SyncProblem.objects.exists()


def test_refused_or_waiting_restore_leaves_fresh_from_unchanged(
    restore_files: Path, drive: Path
) -> None:
    story = make_fiction("Truyện từ chối khôi phục CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    shared = record_now(ENTRY_ENTITY, story.pk)
    assert shared is not None
    local = update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 2})
    assert services.sync_now(now=NOW).sent == 2

    # Hold a peer conflict in the backup, then resolve on laptop so own bundle 3 waits when
    # laptop-2 is missing.
    peer_rev = uuid4()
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
    assert services.apply_received(now=NOW) == 1
    backup_name = services.backup_now(now=NOW)
    resolution = uuid4()
    deliver(
        drive,
        [
            item(
                ENTRY_ENTITY,
                story.pk,
                base=local.rev,
                rev=resolution,
                record=with_rev(shared, resolution),
            )
        ],
    )
    assert services.apply_received(now=NOW) == 1
    update_fiction(story.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 3})
    assert services.sync_now(now=NOW).sent == 3
    _save_db(restore_files)
    before_bytes = restore_files.read_bytes()

    # Refused because confirm declined.
    assert not services.restore_backup(backup_name, now=NOW, confirm=lambda _: False)
    assert restore_files.read_bytes() == before_bytes
    assert Machine.objects.get().fresh_from == 0

    # Refused because own bundle 3 is missing.
    file_three = drive / "desktop-000003.age"
    three_bytes = file_three.read_bytes()
    file_three.unlink()
    with pytest.raises(services.BackupError, match="000003"):
        services.restore_backup(backup_name, now=NOW)
    assert restore_files.read_bytes() == before_bytes
    assert Machine.objects.get().fresh_from == 0
    file_three.write_bytes(three_bytes)

    # Left waiting (peer slot held while laptop-2 is missing): restore_backup and
    # restore_backup_giving_up both refuse and leave fresh_from untouched.
    file_two = drive / bundle.bundle_file_name("laptop", 2)
    file_two.unlink()
    with pytest.raises(services.BackupError, match=r"chưa xử lý được.*000003\.$"):
        services.restore_backup(backup_name, now=NOW)
    with pytest.raises(services.BackupError, match=r"chưa xử lý được.*000003\.$"):
        services.restore_backup_giving_up(backup_name, now=NOW)
    assert restore_files.read_bytes() == before_bytes
    assert Machine.objects.get().fresh_from == 0

    # Direct catch-up calls also leave fresh_from untouched when lost or waiting.
    backup_copy = restore_files.with_name("backup-copy.sqlite3")
    backup_bytes = (drive.parent / adapters.BACKUP_FOLDER_NAME / backup_name).read_bytes()
    backup_copy.write_bytes(gzip.decompress(adapters.unseal(backup_bytes, SECRET)))
    _load_db(backup_copy)
    file_three.unlink()
    assert transfer.restore_catchup(secret=SECRET, now=NOW, through=3).lost == ("000003",)
    assert Machine.objects.get().fresh_from == 0
    file_three.write_bytes(three_bytes)
    assert transfer.restore_catchup(secret=SECRET, now=NOW, through=3).waiting == ("000003",)
    assert Machine.objects.get().fresh_from == 0
    _load_db(backup_copy)
    assert transfer.restore_catchup_giving_up(secret=SECRET, now=NOW, through=3).waiting == (
        "000003",
    )
    assert Machine.objects.get().fresh_from == 0


@pytest.mark.parametrize(
    ("clock_time", "existing_k"),
    [
        (datetime(2025, 6, 1, tzinfo=UTC), 0),
        (datetime(2025, 6, 1, tzinfo=UTC), 4),
        (NOW, 50_000_000),
    ],
    ids=["before-2026-empty", "before-2026-with-k", "behind-k"],
)
def test_clock_before_2026_or_behind_k_produces_valid_bundle(
    restore_files: Path,
    drive: Path,
    clock_time: datetime,
    existing_k: int,
) -> None:
    if existing_k:
        Machine.objects.update(sequence=existing_k)
        _write_bundle(drive, "desktop", existing_k, now=clock_time)
    name = services.backup_now(now=NOW)
    _save_db(restore_files)

    assert services.restore_backup(name, now=clock_time)
    _load_db(restore_files)
    assert Machine.objects.get().fresh_from == existing_k + 1

    sent = services.sync_now(now=clock_time).sent
    assert sent == existing_k + 2
    opened = _read_bundle(drive, "desktop", sent)
    assert opened.gives_up is not None
    assert 1 <= opened.gives_up < opened.sequence
    assert opened.gives_up == existing_k + 1


def test_give_up_over_millions_writes_a_handful_of_rows(restore_files: Path, drive: Path) -> None:
    # Peer give-up over ~30 million numbers: only the closing bundle (and any existing waiting row).
    deliver(drive, [], [])
    assert services.apply_received(now=NOW) == 2
    _write_bundle(drive, "laptop", 30_000_000, gives_up=3)
    assert services.pull(now=NOW) == 1
    assert list(
        ReceivedBundle.objects.filter(machine="laptop")
        .order_by("sequence")
        .values_list("sequence", flat=True)
    ) == [1, 2, 30_000_000]

    # Own --give-up over ~30 million numbers: only readable files in the range and last.
    backup_zero = services.backup_now(now=NOW)
    _write_bundle(drive, "desktop", 30_000_000)
    Machine.objects.update(sequence=30_000_000)
    _save_db(restore_files)

    assert services.restore_backup_giving_up(backup_zero, now=NOW)
    _load_db(restore_files)
    assert list(
        ReceivedBundle.objects.filter(machine="desktop")
        .order_by("sequence")
        .values_list("sequence", flat=True)
    ) == [30_000_000]
    assert GiveUp.objects.get(machine="desktop", before_sequence__isnull=True).from_sequence == 1


@pytest.mark.parametrize("race", ["receipt", "seen"])
def test_late_pull_does_not_bring_a_closed_number_back(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    race: str,
) -> None:
    story = make_fiction("Truyện kéo trễ CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    record = record_now(ENTRY_ENTITY, story.pk)
    assert record is not None
    record["entry"]["nsfw"] = True
    hide_rev = new_id()
    hide_item = item(
        ENTRY_ENTITY, story.pk, base=story.rev, rev=hide_rev, record=with_rev(record, hide_rev)
    )

    deliver(drive, [], [])
    assert services.apply_received(now=NOW) == 2

    target_seq = 3 if race == "receipt" else 4
    target_name = bundle.bundle_file_name("laptop", target_seq)
    _write_bundle(drive, "laptop", target_seq, hide_item)
    _write_bundle(drive, "laptop", 10, gives_up=3)

    interleaved = False

    class LatePullFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            nonlocal interleaved
            data = super().read(name)
            if name == target_name and not interleaved:
                interleaved = True
                # Another pull finishes first while target_name was missing there,
                # closing 3..9 via 10 (gives_up=3).
                saved = (self.path / target_name).read_bytes()
                (self.path / target_name).unlink()
                try:
                    with monkeypatch.context() as inner:
                        inner.setattr(adapters, "sync_folder", lambda: adapters.SyncFolder(drive))
                        assert services.pull(now=NOW) == 1
                finally:
                    (self.path / target_name).write_bytes(saved)
            return data

    monkeypatch.setattr(adapters, "sync_folder", lambda: LatePullFolder(drive))
    assert services.pull(now=NOW) == 0
    assert interleaved
    assert list(
        ReceivedBundle.objects.filter(machine="laptop")
        .order_by("sequence")
        .values_list("sequence", flat=True)
    ) == [1, 2, 10]
    assert not SeenBundle.objects.filter(machine="laptop", sequence=target_seq).exists()
    # Bundle 10 is synthetic with no resend, so this checks that the ignored late file did not
    # enforce its own hide.
    assert list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()


def test_restore_copy_whose_sequence_was_given_up_resends_records_to_laptop(
    restore_files: Path, drive: Path
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    story_x = make_fiction(
        "Truyện X gửi lại từ bản sao lưu CANARY-PRIVATE", override=Sensitivity.PUBLIC
    )
    story_y = make_fiction("Truyện Y ẩn ở nhánh cũ CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    two_days_ago = NOW - timedelta(days=2)
    yesterday = NOW - timedelta(days=1)
    assert services.sync_now(now=two_days_ago).sent == 1
    k0 = services.backup_now(now=two_days_ago)

    # Laptop syncs bundle 1.
    _save_db(restore_files)
    _load_db(peer_db)
    assert services.sync_now(now=two_days_ago).applied == 1
    _save_db(peer_db)

    # Desktop edits X, pushes bundle 2, takes manual backup k1 (no OutgoingBundle), then file 2
    # vanishes.
    _load_db(restore_files)
    edited_x = update_fiction(story_x.pk, mode=PRIVATE, now=yesterday, changes={"chapter_count": 7})
    assert services.sync_now(now=yesterday).sent == 2
    assert not OutgoingBundle.objects.exists()
    k1 = services.backup_now(now=yesterday)
    (drive / bundle.bundle_file_name("desktop", 2)).unlink()

    # Desktop restores k0, hides Y, pushes fresh bundle s+1 declaring gives_up=2; laptop closes
    # [2, s+1).
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(k0, now=NOW)
    _load_db(restore_files)
    vault.set_sensitivity(story_y.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    fresh_one = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == fresh_one
    assert _read_bundle(drive, "desktop", fresh_one).gives_up == 2
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    _save_db(peer_db)

    # Desktop restores k1 (Machine.sequence=2, no OutgoingBundle): replays s+1 (gives_up=2 <= 2),
    # keeps Y hidden, declares gives_up=2 and resends X at a fresh number.
    t2 = NOW + timedelta(seconds=5)
    assert services.restore_backup(k1, now=t2)
    _load_db(restore_files)
    assert not list_fiction(mode=PUBLIC).filter(pk=story_y.pk).exists()
    assert Entry.objects.get(pk=story_x.pk).rev == edited_x.rev
    fresh_two = fresh_sequence(t2, known=fresh_one)
    assert services.sync_now(now=t2).sent == fresh_two
    resent = _read_bundle(drive, "desktop", fresh_two)
    assert resent.gives_up == 2
    assert str(story_x.pk) in {row["id"] for row in resent.changes}
    expected_snapshot = _synced_snapshot()
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=t2).applied == 1
    assert Entry.objects.get(pk=story_x.pk).rev == edited_x.rev
    assert not list_fiction(mode=PUBLIC).filter(pk=story_y.pk).exists()
    assert _synced_snapshot() == expected_snapshot
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


def test_own_fresh_jump_arriving_before_push_is_received_and_allows_push(
    restore_files: Path, drive: Path
) -> None:
    _, backup_four, empty_db, _ = _push_four_and_backup(restore_files)

    # First restore at t1 produces s1+1 (gives_up=5) and s1+2.
    t1 = NOW
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=t1)
    _load_db(restore_files)
    story_a = make_fiction("Truyện đợt 1a CANARY-PRIVATE")
    s1_one = services.sync_now(now=t1).sent
    assert s1_one == fresh_sequence(t1, known=4)
    story_b = make_fiction("Truyện đợt 1b CANARY-PRIVATE")
    s1_two = services.sync_now(now=t1).sent
    assert s1_two == s1_one + 1

    # Hide s1+1 and s1+2 while performing a second restore of backup 4 at t2.
    saved = {
        seq: (drive / bundle.bundle_file_name("desktop", seq)).read_bytes()
        for seq in (s1_one, s1_two)
    }
    for seq in (s1_one, s1_two):
        (drive / bundle.bundle_file_name("desktop", seq)).unlink()

    t2 = t1 + timedelta(seconds=10)
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=t2)
    _load_db(restore_files)
    restored_state = restore_files.with_name("restored-before-jump.sqlite3")
    _save_db(restored_state)

    # Drive brings s1+1 (gives_up=5) and s1+2 before desktop pushes.
    for seq, data in saved.items():
        (drive / bundle.bundle_file_name("desktop", seq)).write_bytes(data)

    story_c = make_fiction("Truyện đợt 2 CANARY-PRIVATE")
    result = services.sync_now(now=t2)
    s2_one = fresh_sequence(t2, known=s1_two)
    assert result.sent == s2_one
    assert result.received == 2
    assert {story_a.pk, story_b.pk, story_c.pk} <= set(Entry.objects.values_list("pk", flat=True))
    assert not SyncProblem.objects.exists()
    assert not SeenBundle.objects.filter(machine="desktop").exists()
    pushed = _read_bundle(drive, "desktop", s2_one)
    assert pushed.gives_up == s1_two + 1
    assert str(story_c.pk) in {row["id"] for row in pushed.changes}

    # A readable own file 6 between missing 5 and s1+1 still stops at GAP 5 and refuses to push.
    (drive / bundle.bundle_file_name("desktop", s2_one)).unlink()
    _load_db(restored_state)
    _write_bundle(drive, "desktop", 6)
    blocked = services.sync_now(now=t2)
    assert blocked.sent is None
    assert SyncProblem.objects.get(machine="desktop").sequence == 5


@pytest.mark.parametrize("phase", ["empty-waiting", "after-early-apply"])
def test_concurrent_pull_receiving_five_prevents_other_pull_giving_up_five_unapplied(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    story_five = make_fiction(
        "Truyện gói năm đồng thời CANARY-PRIVATE", override=Sensitivity.PUBLIC
    )
    record_five = record_now(ENTRY_ENTITY, story_five.pk)
    assert record_five is not None
    item_five = item(ENTRY_ENTITY, story_five.pk, base=None, rev=story_five.rev, record=record_five)
    forget(story_five.pk)

    story_six = make_fiction("Truyện gói sáu đồng thời CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    record_six = record_now(ENTRY_ENTITY, story_six.pk)
    assert record_six is not None
    item_six = item(ENTRY_ENTITY, story_six.pk, base=None, rev=story_six.rev, record=record_six)
    forget(story_six.pk)

    deliver(drive, [], [], [], [])  # bundles 1..4
    assert services.apply_received(now=NOW) == 4
    fresh_seq = fresh_sequence(NOW, known=6)
    fresh_names = {
        bundle.bundle_file_name("laptop", fresh_seq),
        bundle.bundle_file_name("laptop", fresh_seq + 1),
    }

    class PeerPullBeforeFresh(adapters.SyncFolder):
        def names(self) -> list[str]:
            return [name for name in super().names() if name not in fresh_names]

    if phase == "empty-waiting":
        raced_seq = 5
        raced_file = _write_bundle(drive, "laptop", 5, item_five)
        raced_bytes = raced_file.read_bytes()
        raced_file.unlink()
        expected_sent_back = {str(story_five.pk)}
    else:
        raced_seq = 6
        _write_bundle(drive, "laptop", 5, item_five)
        assert services.pull(now=NOW) == 1
        raced_file = _write_bundle(drive, "laptop", 6, item_six)
        raced_bytes = raced_file.read_bytes()
        raced_file.unlink()
        expected_sent_back = {str(story_five.pk), str(story_six.pk)}

    _write_bundle(drive, "laptop", fresh_seq, gives_up=5)
    _write_bundle(drive, "laptop", fresh_seq + 1)

    raced = False

    def run_pull_b() -> None:
        nonlocal raced
        raced = True
        raced_file.write_bytes(raced_bytes)
        with monkeypatch.context() as peer_patch:
            peer_patch.setattr(adapters, "sync_folder", lambda: PeerPullBeforeFresh(drive))
            assert services.pull(now=NOW) == 1

    if phase == "empty-waiting":
        real_waiting = transfer._waiting_in_range

        def racing_waiting(machine: str, *, first: int, before: int) -> set[int]:
            result = real_waiting(machine, first=first, before=before)
            if not raced and machine == "laptop" and before == fresh_seq:
                # Pull A saw no waiting rows; Pull B now receives readable bundle 5.
                run_pull_b()
            return result

        monkeypatch.setattr(transfer, "_waiting_in_range", racing_waiting)
    else:
        real_apply = services.apply_received

        def racing_apply(*, now: datetime) -> int:
            applied = real_apply(now=now)
            if not raced:
                # Pull A applied 5; Pull B now receives readable bundle 6 before A's receipt txn.
                run_pull_b()
            return applied

        monkeypatch.setattr(transfer, "apply_received", racing_apply)

    assert services.pull(now=NOW) == 0
    assert raced
    raced_receipt = ReceivedBundle.objects.get(machine="laptop", sequence=raced_seq)
    assert raced_receipt.given_up_at is None
    assert raced_receipt.applied_at is None
    assert not ReceivedBundle.objects.filter(machine="laptop", sequence__gte=fresh_seq).exists()

    # Next sync applies the raced bundle and fresh_seq; the push after sends it back.
    services.sync_now(now=NOW)
    raced_receipt.refresh_from_db()
    assert raced_receipt.applied_at == NOW
    assert raced_receipt.given_up_at is None
    assert Entry.objects.filter(pk=story_five.pk).exists()
    if phase == "after-early-apply":
        assert Entry.objects.filter(pk=story_six.pk).exists()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=fresh_seq).applied_at == NOW
    assert ReceivedBundle.objects.get(machine="laptop", sequence=fresh_seq + 1).applied_at == NOW
    sent_back = services.sync_now(now=NOW).sent
    assert sent_back is not None
    assert expected_sent_back <= {
        row["id"] for row in _read_bundle(drive, "desktop", sent_back).changes
    }


def test_scan_own_reports_run_when_gives_up_exceeds_run_start_and_formats_range_text(
    restore_files: Path, drive: Path
) -> None:
    _, backup_four, _, _ = _push_four_and_backup(restore_files)
    fresh_seq = fresh_sequence(NOW, known=4)
    _write_bundle(drive, "desktop", fresh_seq, gives_up=6)
    Machine.objects.update(sequence=fresh_seq)
    _save_db(restore_files)

    # 6..(fresh_seq - 1) are declared by fresh_seq; only 000005 is lost (no "trở đi").
    with pytest.raises(services.BackupError) as exc_info:
        services.restore_backup(backup_four, now=NOW)
    message = str(exc_info.value)
    assert "máy này: 000005." in message
    assert "trở đi" not in message
    assert f"{fresh_seq - 1}" not in message

    # --give-up still announces the open-ended range and declares from 5.
    output = StringIO()
    call_command("restore_backup", backup_four, "--give-up", "--yes", stdout=output)
    assert "Bỏ hẳn các gói từ 000005 trở đi của máy này" in output.getvalue()
    assert f"{fresh_seq}" not in output.getvalue()
    _load_db(restore_files)
    pushed = services.sync_now(now=NOW).sent
    assert pushed is not None
    assert _read_bundle(drive, "desktop", pushed).gives_up == 5


def test_scan_own_formats_exact_runs_and_only_trailing_through_uses_tro_di(
    restore_files: Path, drive: Path
) -> None:
    _, backup_four, _, _ = _push_four_and_backup(restore_files)
    for number in range(8, 12):
        _write_bundle(drive, "desktop", number)
    Machine.objects.update(sequence=12)
    _save_db(restore_files)

    # Missing 5-7, readable 8-11, missing 12: exact runs, never drops 12, no "trở đi".
    with pytest.raises(services.BackupError) as exc_info:
        services.restore_backup(backup_four, now=NOW)
    message = str(exc_info.value)
    assert "máy này: 000005-000007, 000012." in message
    assert "trở đi" not in message

    # Missing 5-7, readable 8-11, missing 12..fresh_seq: only final trailing run uses "trở đi".
    fresh_seq = fresh_sequence(NOW, known=12)
    Machine.objects.update(sequence=fresh_seq)
    _save_db(restore_files)
    with pytest.raises(services.BackupError) as exc_info:
        services.restore_backup(backup_four, now=NOW)
    assert "máy này: 000005-000007, từ 000012 trở đi." in str(exc_info.value)

    # Nothing readable after 4, missing 5..fresh_seq: final trailing run uses "trở đi".
    for number in range(8, 12):
        (drive / bundle.bundle_file_name("desktop", number)).unlink()
    with pytest.raises(services.BackupError) as exc_info:
        services.restore_backup(backup_four, now=NOW)
    assert "máy này: từ 000005 trở đi." in str(exc_info.value)


@pytest.mark.parametrize("how", ["nsfw", "private", "delete"])
def test_duplicate_receipt_still_reads_ahead_peer_hides_before_apply(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    story = make_fiction("Truyện ẩn khi kéo trùng CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    assert services.sync_now(now=NOW).sent == 1
    assert not list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()
    base_rev = story.rev
    base_record = record_now(ENTRY_ENTITY, story.pk)
    assert base_record is not None

    # Laptop bundle 5 makes story PUBLIC; bundle 6 hides or deletes it.
    unhidden_rev = new_id()
    unhidden_record = dict(base_record, entry=dict(base_record["entry"]))
    unhidden_record["entry"]["sensitivity_override"] = Sensitivity.PUBLIC
    unhidden_record["entry"]["nsfw"] = False
    item_five = item(
        ENTRY_ENTITY,
        story.pk,
        base=base_rev,
        rev=unhidden_rev,
        record=with_rev(unhidden_record, unhidden_rev),
    )
    hidden_rev = new_id()
    if how == "delete":
        hidden_item = item(
            ENTRY_ENTITY,
            story.pk,
            base=unhidden_rev,
            rev=hidden_rev,
            record=None,
            operation="tombstone",
        )
    else:
        hidden_record = dict(unhidden_record, entry=dict(unhidden_record["entry"]))
        if how == "nsfw":
            hidden_record["entry"]["nsfw"] = True
        else:
            hidden_record["entry"]["sensitivity_override"] = Sensitivity.PRIVATE
        hidden_item = item(
            ENTRY_ENTITY,
            story.pk,
            base=unhidden_rev,
            rev=hidden_rev,
            record=with_rev(hidden_record, hidden_rev),
        )

    deliver(drive, [], [], [], [])  # bundles 1..4
    assert services.apply_received(now=NOW) == 4
    fresh_seq = fresh_sequence(NOW, known=5)
    _write_bundle(drive, "laptop", 5, item_five)
    _write_bundle(drive, "laptop", fresh_seq, gives_up=6)
    _write_bundle(drive, "laptop", fresh_seq + 1, hidden_item)

    five_name = bundle.bundle_file_name("laptop", 5)
    later_names = {
        bundle.bundle_file_name("laptop", fresh_seq),
        bundle.bundle_file_name("laptop", fresh_seq + 1),
    }
    raced = False
    public_when_five_committed: list[bool] = []

    class PeerPullOnlyFive(adapters.SyncFolder):
        def names(self) -> list[str]:
            return [name for name in super().names() if name not in later_names]

    class PullARacesPullBOnFive(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            nonlocal raced
            if name == five_name and connection.in_atomic_block:
                transaction.on_commit(
                    lambda: public_when_five_committed.append(
                        vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
                    )
                )
            data = super().read(name)
            if name == five_name and not raced:
                raced = True
                # Pull B receives 5 before Pull A records 5 (and has not seen F or F+1 yet).
                with monkeypatch.context() as peer_patch:
                    peer_patch.setattr(adapters, "sync_folder", lambda: PeerPullOnlyFive(drive))
                    assert services.pull(now=NOW) == 1
            return data

    monkeypatch.setattr(adapters, "sync_folder", lambda: PullARacesPullBOnFive(drive))
    services.sync_now(now=NOW)
    assert raced
    assert public_when_five_committed == [False]
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story.pk).exists()
    assert SeenBundle.objects.filter(machine="laptop", sequence=fresh_seq + 1).exists()
    assert ReceivedBundle.objects.get(machine="laptop", sequence=5).applied_at == NOW


def test_replayed_own_bundle_inside_replayed_give_up_is_resent_to_laptop(
    restore_files: Path, drive: Path
) -> None:
    _, backup_four, empty_db, peer_db = _push_four_and_backup(restore_files)
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW - timedelta(days=1)).applied == 4
    _save_db(peer_db)

    # Desktop pushes bundle 5 with story_five.
    _load_db(restore_files)
    story_five = make_fiction("Truyện gói năm ẩn rồi hiện CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 5
    five_path = drive / bundle.bundle_file_name("desktop", 5)
    five_bytes = five_path.read_bytes()

    # Drive hides bundle 5; desktop restores backup 4 and pushes F1 (gives_up=5).
    five_path.unlink()
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=NOW)
    _load_db(restore_files)
    f1 = fresh_sequence(NOW, known=4)
    assert services.sync_now(now=NOW).sent == f1
    assert _read_bundle(drive, "desktop", f1).gives_up == 5
    _save_db(restore_files)

    # Laptop receives F1 while 5 is hidden and closes [5, F1) unapplied.
    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not Entry.objects.filter(pk=story_five.pk).exists()
    _save_db(peer_db)

    # Drive makes 5 visible again alongside F1; desktop restores backup 4 again.
    five_path.write_bytes(five_bytes)
    t2 = NOW + timedelta(seconds=5)
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=t2)
    _load_db(restore_files)
    assert Entry.objects.filter(pk=story_five.pk).exists()
    f2 = fresh_sequence(t2, known=f1)
    assert services.sync_now(now=t2).sent == f2
    sent = _read_bundle(drive, "desktop", f2)
    assert sent.gives_up == 5
    assert str(story_five.pk) in {row["id"] for row in sent.changes}
    expected_synced = _synced_snapshot()
    _save_db(restore_files)

    # Laptop receives F2: story_five reaches laptop, both machines equal, nothing open.
    _load_db(peer_db)
    assert services.sync_now(now=t2).applied == 1
    assert Entry.objects.filter(pk=story_five.pk).exists()
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()

    # Ordinary restore without bundle 5 in [5, F1) adds no open GiveUp from 5.
    five_path.unlink()
    (drive / bundle.bundle_file_name("desktop", f2)).unlink()
    t3 = NOW + timedelta(seconds=10)
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(backup_four, now=t3)
    _load_db(restore_files)
    assert not GiveUp.objects.filter(machine="desktop", before_sequence__isnull=True).exists()
    f3 = fresh_sequence(t3, known=f1)
    assert services.sync_now(now=t3).sent == f3
    ordinary = _read_bundle(drive, "desktop", f3)
    assert (ordinary.gives_up, ordinary.changes) == (f1 + 1, [])


def test_restore_k1_with_absent_waiting_two_while_drive_hides_f_resends_x_under_fresh_number(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    story_x = make_fiction("Truyện X chờ gửi bị che F CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    story_y = make_fiction("Truyện Y ẩn trong F CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    earlier = NOW - timedelta(days=1)
    assert services.sync_now(now=earlier).sent == 1
    k0 = services.list_backups()[0].name
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=earlier).applied == 1
    _save_db(peer_db)

    # Desktop edits X, push 2 fails -> k1 holds waiting OutgoingBundle(2) with file 2 absent.
    _load_db(restore_files)
    edited_x = update_fiction(story_x.pk, mode=PRIVATE, now=NOW, changes={"chapter_count": 5})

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
    assert not (drive / "desktop-000002.age").exists()

    # Restore k0 -> hide Y -> push F1 (gives_up=2); laptop receives F1 and closes [2, F1).
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(k0, now=NOW)
    _load_db(restore_files)
    vault.set_sensitivity(story_y.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW)
    f1 = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == f1
    f1_path = drive / bundle.bundle_file_name("desktop", f1)
    f1_bytes = f1_path.read_bytes()
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    _save_db(peer_db)

    # Drive hides F1; desktop restores k1: waiting 2 is dropped and declared given up at restore.
    f1_path.unlink()
    t2 = NOW + timedelta(seconds=5)
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(k1, now=t2)
    _load_db(restore_files)
    assert not OutgoingBundle.objects.exists()
    f2 = fresh_sequence(t2, known=2)
    assert f2 > f1
    assert services.sync_now(now=t2).sent == f2
    assert not (drive / "desktop-000002.age").exists()
    sent = _read_bundle(drive, "desktop", f2)
    assert sent.gives_up == 2
    assert str(story_x.pk) in {row["id"] for row in sent.changes}
    _save_db(restore_files)

    # Drive brings F1 back; laptop applies F2, then sends F1's hide of Y back to desktop.
    f1_path.write_bytes(f1_bytes)
    _load_db(peer_db)
    assert services.sync_now(now=t2).applied == 1
    assert Entry.objects.get(pk=story_x.pk).rev == edited_x.rev
    assert not list_fiction(mode=PUBLIC).filter(pk=story_y.pk).exists()
    assert services.sync_now(now=t2).sent is not None
    _save_db(peer_db)

    _load_db(restore_files)
    services.sync_now(now=t2)
    expected_synced = _synced_snapshot()
    assert Entry.objects.get(pk=story_x.pk).rev == edited_x.rev
    assert not list_fiction(mode=PUBLIC).filter(pk=story_y.pk).exists()
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()

    _load_db(peer_db)
    services.sync_now(now=t2)
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


@pytest.mark.parametrize("how", ["nsfw", "private"])
def test_dropped_waiting_bundle_carrying_hide_delivers_record_hidden_to_laptop(
    restore_files: Path,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    story = make_fiction("Truyện ẩn trong gói chờ CANARY-PRIVATE", override=Sensitivity.PUBLIC)
    assert services.sync_now(now=NOW - timedelta(days=1)).sent == 1
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW - timedelta(days=1)).applied == 1
    assert list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()
    _save_db(peer_db)

    _load_db(restore_files)
    if how == "nsfw":
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=True, now=NOW
        )
    else:
        vault.set_sensitivity(
            story.pk, mode=PRIVATE, override=Sensitivity.PRIVATE, nsfw=False, now=NOW
        )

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
    assert not (drive / "desktop-000002.age").exists()

    # Restore k1: waiting 2 is dropped at restore and its hide is resent in the fresh bundle.
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(k1, now=NOW)
    _load_db(restore_files)
    assert not OutgoingBundle.objects.exists()
    fresh_seq = fresh_sequence(NOW, known=2)
    assert services.sync_now(now=NOW).sent == fresh_seq
    assert not (drive / "desktop-000002.age").exists()
    expected_synced = _synced_snapshot()
    _save_db(restore_files)

    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not list_fiction(mode=PUBLIC).filter(pk=story.pk).exists()
    peer_story = Entry.objects.get(pk=story.pk)
    assert peer_story.nsfw is (how == "nsfw")
    assert peer_story.sensitivity_override == (
        Sensitivity.PUBLIC if how == "nsfw" else Sensitivity.PRIVATE
    )
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    assert not SyncProblem.objects.exists()


def test_restore_newest_backup_with_absent_n_causes_no_conflict_when_laptop_edited_since(
    restore_files: Path, drive: Path
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    # Desktop creates X (r1) and pushes bundle 1: newest push backup holds OutgoingBundle(1).
    story_x = make_fiction("Truyện X bản sao lưu mới nhất CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    newest = services.list_backups()[0].name
    file_one = drive / bundle.bundle_file_name("desktop", 1)
    assert file_one.exists()
    _save_db(restore_files)

    # Laptop receives bundle 1 (r1) and edits X to r2.
    t1 = NOW + timedelta(seconds=1)
    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    edited_x = update_fiction(story_x.pk, mode=PRIVATE, now=t1, changes={"chapter_count": 9})
    r2 = edited_x.rev
    _save_db(peer_db)

    # Desktop restores newest backup on a new disk while Drive has not yet downloaded file 1.
    file_one.unlink()
    t2 = NOW + timedelta(seconds=5)
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(newest, now=t2)
    _load_db(restore_files)
    assert not OutgoingBundle.objects.exists()

    fresh_seq = fresh_sequence(t2, known=1)
    assert services.sync_now(now=t2).sent == fresh_seq
    assert not file_one.exists()
    resent = _read_bundle(drive, "desktop", fresh_seq)
    assert resent.gives_up == 1
    assert str(story_x.pk) in {row["id"] for row in resent.changes}
    _save_db(restore_files)

    # Laptop applies the fresh bundle (r1 is an ancestor of r2 -> STALE, no conflict) and pushes r2.
    _load_db(peer_db)
    laptop_result = services.sync_now(now=t2)
    assert laptop_result.applied == 1
    assert laptop_result.sent == 1
    assert Entry.objects.get(pk=story_x.pk).rev == r2
    assert not Conflict.objects.exists()
    assert not SyncProblem.objects.exists()
    expected_synced = _synced_snapshot()
    _save_db(peer_db)

    # Desktop pulls laptop's bundle carrying r2: both machines equal at r2, no conflicts.
    _load_db(restore_files)
    assert services.sync_now(now=t2).applied == 1
    assert Entry.objects.get(pk=story_x.pk).rev == r2
    assert _synced_snapshot() == expected_synced
    assert not Conflict.objects.exists()
    assert not SyncProblem.objects.exists()


@pytest.mark.parametrize("how", ["private", "nsfw"])
def test_send_back_of_hidden_ancestor_after_local_unhide_opens_conflict_and_stays_hidden(
    restore_files: Path, drive: Path, how: str
) -> None:
    empty_db = restore_files.with_name("empty.sqlite3")
    peer_db = restore_files.with_name("peer.sqlite3")
    _save_db(empty_db)
    _save_db(peer_db)
    _setup_laptop(peer_db)
    _load_db(empty_db)

    # Desktop creates hidden X (r1) and pushes bundle 1: newest push backup holds waiting 1.
    story_x = make_fiction(
        "Truyện X ẩn gửi lại sau khi bỏ ẩn CANARY-PRIVATE",
        override=Sensitivity.PRIVATE if how == "private" else Sensitivity.PUBLIC,
        nsfw=how == "nsfw",
    )
    r1 = story_x.rev
    assert services.sync_now(now=NOW).sent == 1
    newest = services.list_backups()[0].name
    file_one = drive / bundle.bundle_file_name("desktop", 1)
    assert file_one.exists()
    _save_db(restore_files)

    # Laptop receives bundle 1 (r1 hidden).
    _load_db(peer_db)
    assert services.sync_now(now=NOW).applied == 1
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story_x.pk).exists()
    _save_db(peer_db)

    # Desktop restores newest backup with file 1 absent and resends X at r1 in fresh_seq.
    file_one.unlink()
    t1 = NOW + timedelta(seconds=5)
    _lose_live_db(restore_files, empty_db)
    assert services.restore_backup(newest, now=t1)
    _load_db(restore_files)
    fresh_seq = fresh_sequence(t1, known=1)
    assert services.sync_now(now=t1).sent == fresh_seq
    _save_db(restore_files)

    # Laptop applies fresh_seq (gives_up=1) and sends back r1 (PRIVATE or NSFW).
    _load_db(peer_db)
    assert services.sync_now(now=t1).applied == 1
    assert services.sync_now(now=t1).sent == 1
    _save_db(peer_db)

    # Before pulling the send-back, desktop unhides X (r2, PUBLIC) and pushes r2.
    t2 = NOW + timedelta(seconds=10)
    _load_db(restore_files)
    vault.set_sensitivity(story_x.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=t2)
    r2 = Entry.objects.get(pk=story_x.pk).rev
    assert r2 != r1
    assert services.push(now=t2) == fresh_seq + 1
    assert vault_selectors.list_entries(mode=PUBLIC).filter(pk=story_x.pk).exists()

    # Desktop pulls and applies the send-back: conflict opens and X stays hidden in PUBLIC mode.
    assert services.sync_now(now=t2).applied == 1
    conflict = Conflict.objects.get(entity_id=story_x.pk, closed_at__isnull=True)
    assert (conflict.kind, conflict.local_rev) == ("both_edited", r2)
    assert conflict.incoming_item()["rev"] == str(r1)
    assert not vault_selectors.list_entries(mode=PUBLIC).filter(pk=story_x.pk).exists()
    here = Entry.objects.get(pk=story_x.pk)
    assert here.rev == r2
    assert here.nsfw is (how == "nsfw")
    if how == "private":
        assert here.sensitivity_override == Sensitivity.PRIVATE
    assert not SyncProblem.objects.exists()
