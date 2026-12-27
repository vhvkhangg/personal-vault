"""Recovering when a machine's newest bundles vanish from PV-Sync before the other machine
pulls them (docs/modules/sync.md → Slice 8 → The newest bundle gone from the folder)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from apps.fiction.tests.factories import T0, make_fiction
from apps.sync import adapters, bundle, services
from apps.sync.models import Conflict, GiveUp, Machine, OutgoingBundle, SyncProblem
from apps.sync.services.lost import last_received_sequence
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET, TwoMachines, fresh_sequence, snapshot
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, SyncChange
from tests.helpers import make_owner_client

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def pair(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Any) -> tuple[TwoMachines, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    settings.DATA_DIR = data_dir
    keys.set(SECRET)
    machines = TwoMachines(data_dir)
    # Initial sync writes both identity files so both machines are established in the folder.
    machines.sync_both()
    machines.on("desktop")
    return machines, drive


def _read_bundle(drive: Path, machine: str, sequence: int) -> bundle.Bundle:
    return bundle.read_bundle(
        (drive / bundle.bundle_file_name(machine, sequence)).read_bytes(), secret=SECRET
    )


def _sync_until_quiet(machines: TwoMachines, *, rounds: int = 6) -> None:
    for _ in range(rounds):
        first = services.sync_now(now=NOW)
        machines.on("laptop" if machines.playing == "desktop" else "desktop")
        second = services.sync_now(now=NOW)
        if (
            first.sent is None
            and first.received == 0
            and second.sent is None
            and second.received == 0
        ):
            return


def _assert_equal(machines: TwoMachines) -> None:
    current = machines.playing
    other = "laptop" if current == "desktop" else "desktop"
    left = snapshot()
    machines.on(other)
    right = snapshot()
    machines.on(current)
    assert left == right


def test_deleted_and_edited_records_recover_when_newest_bundle_vanishes(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    to_delete = make_fiction("Sẽ xóa hẳn CANARY-PRIVATE", nsfw=True)
    to_edit = make_fiction("Sẽ sửa CANARY-PRIVATE", nsfw=True)
    assert services.sync_now(now=NOW).sent == 1
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1

    machines.on("desktop")
    vault.trash_entry(to_delete.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(to_delete.pk, mode=PRIVATE)
    vault.set_rating(to_edit.pk, mode=PRIVATE, rating=9, now=T0)
    assert services.sync_now(now=NOW).sent == 2
    (drive / bundle.bundle_file_name("desktop", 2)).unlink()

    # Desktop notices H=1 < N=2 and sends bundle 3 giving up 2.
    assert services.sync_now(now=NOW).sent == 3
    sent = _read_bundle(drive, "desktop", 3)
    assert sent.gives_up == 2
    assert not GiveUp.objects.filter(before_sequence__isnull=True).exists()

    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    assert not SyncProblem.objects.exists()
    assert not Conflict.objects.exists()
    _assert_equal(machines)


def test_last_two_files_gone_gives_up_from_the_lower_one(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    make_fiction("Truyện gốc")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1

    machines.on("desktop")
    make_fiction("Truyện trong gói 2")
    assert services.sync_now(now=NOW).sent == 2
    make_fiction("Truyện trong gói 3")
    assert services.sync_now(now=NOW).sent == 3
    (drive / bundle.bundle_file_name("desktop", 2)).unlink()
    (drive / bundle.bundle_file_name("desktop", 3)).unlink()

    assert services.sync_now(now=NOW).sent == 4
    assert _read_bundle(drive, "desktop", 4).gives_up == 2

    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    assert not SyncProblem.objects.exists()
    _assert_equal(machines)


def test_both_machines_lose_last_two_bundles_at_once_and_settle(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    make_fiction("Mốc chung")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    make_fiction("Mốc laptop")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("desktop")
    assert services.sync_now(now=NOW).applied == 1

    # Desktop pushes 2 and 3; laptop pushes 2 and 3; neither pulls the other's 2 and 3 first.
    make_fiction("Desktop gói 2")
    assert services.push(now=NOW) == 2
    make_fiction("Desktop gói 3")
    assert services.push(now=NOW) == 3
    assert last_received_sequence("laptop") == 1

    machines.on("laptop")
    make_fiction("Laptop gói 2")
    assert services.push(now=NOW) == 2
    make_fiction("Laptop gói 3")
    assert services.push(now=NOW) == 3
    assert last_received_sequence("desktop") == 1

    for owner in ("desktop", "laptop"):
        for seq in (2, 3):
            (drive / bundle.bundle_file_name(owner, seq)).unlink()

    machines.on("desktop")
    _sync_until_quiet(machines)
    _assert_equal(machines)

    for owner in ("desktop", "laptop"):
        machines.on(owner)
        assert not SyncProblem.objects.exists()
        assert not Conflict.objects.exists()
        assert not GiveUp.objects.filter(before_sequence__isnull=True).exists()
        quiet = services.sync_now(now=NOW)
        assert (quiet.sent, quiet.received, quiet.applied) == (None, 0, 0)


def test_emptying_pv_sync_with_unreceived_bundles_and_edits_on_both_machines_settles(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    make_fiction("Mốc chung")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    make_fiction("Mốc laptop")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("desktop")
    assert services.sync_now(now=NOW).applied == 1

    # Both machines push unreceived bundles 2 and 3.
    make_fiction("Desktop gói 2")
    assert services.push(now=NOW) == 2
    make_fiction("Desktop gói 3")
    assert services.push(now=NOW) == 3
    assert last_received_sequence("laptop") == 1

    machines.on("laptop")
    make_fiction("Laptop gói 2")
    assert services.push(now=NOW) == 2
    make_fiction("Laptop gói 3")
    assert services.push(now=NOW) == 3
    assert last_received_sequence("desktop") == 1

    # Empty all of PV-Sync (every bundle and both identity files), then both edit again.
    for path in drive.iterdir():
        path.unlink()
    make_fiction("Laptop sửa sau khi xóa thư mục")
    machines.on("desktop")
    make_fiction("Desktop sửa sau khi xóa thư mục")

    # Round 1 only rewrites each machine's identity file and sends nothing (folder looked empty).
    first = services.sync_now(now=NOW)
    assert (first.sent, first.received) == (None, 0)
    machines.on("laptop")
    second = services.sync_now(now=NOW)
    assert (second.sent, second.received) == (None, 0)
    machines.on("desktop")

    # Now both identity files are present: subsequent rounds declare from 1 and settle equal.
    _sync_until_quiet(machines, rounds=8)
    _assert_equal(machines)
    for owner in ("desktop", "laptop"):
        machines.on(owner)
        assert not SyncProblem.objects.exists()
        assert not Conflict.objects.exists()
        assert not GiveUp.objects.filter(before_sequence__isnull=True).exists()
        quiet = services.sync_now(now=NOW)
        assert (quiet.sent, quiet.received, quiet.applied) == (None, 0, 0)


def test_lost_bundle_marking_story_nsfw_hides_it_as_404_in_public_after_resend(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    story = make_fiction("Truyện sẽ đánh dấu CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    public_client = make_owner_client()
    assert public_client.get(f"/api/entries/{story.pk}").status_code == 200

    machines.on("desktop")
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=T0)
    assert services.sync_now(now=NOW).sent == 2
    (drive / bundle.bundle_file_name("desktop", 2)).unlink()

    assert services.sync_now(now=NOW).sent == 3
    assert _read_bundle(drive, "desktop", 3).gives_up == 2

    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    response = public_client.get(f"/api/entries/{story.pk}")
    assert response.status_code == 404
    assert "CANARY-PRIVATE" not in response.content.decode()


def test_laptop_already_received_n_settles_with_no_false_conflict(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    story = make_fiction("Truyện đã nhận")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1

    machines.on("desktop")
    vault.set_rating(story.pk, mode=PRIVATE, rating=7, now=T0)
    assert services.sync_now(now=NOW).sent == 2
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1

    # File 2 is removed after laptop already received it.
    (drive / bundle.bundle_file_name("desktop", 2)).unlink()
    machines.on("desktop")
    assert services.sync_now(now=NOW).sent == 3
    assert _read_bundle(drive, "desktop", 3).gives_up == 2

    _sync_until_quiet(machines)
    _assert_equal(machines)
    for owner in ("desktop", "laptop"):
        machines.on(owner)
        assert not Conflict.objects.exists()
        assert not SyncProblem.objects.exists()
        assert services.sync_now(now=NOW).sent is None


def test_lost_bundle_holding_only_an_ask_travels_again(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    # Laptop pushes 1 and 2; laptop's 1 vanishes so desktop gets a gap and asks for 1.
    machines.on("laptop")
    make_fiction("Laptop gói 1")
    assert services.sync_now(now=NOW).sent == 1
    make_fiction("Laptop gói 2")
    assert services.sync_now(now=NOW).sent == 2
    (drive / bundle.bundle_file_name("laptop", 1)).unlink()

    machines.on("desktop")
    services.sync_now(now=NOW)
    assert SyncProblem.objects.get(machine="laptop").sequence == 1
    services.ask_resend(machine="laptop", sequence=1, now=NOW)
    assert services.sync_now(now=NOW).sent == 1
    first_ask = _read_bundle(drive, "desktop", 1)
    assert (first_ask.asks, first_ask.changes) == ({"laptop": 1}, [])

    # Desktop's ask-only bundle 1 vanishes before laptop pulls it.
    (drive / bundle.bundle_file_name("desktop", 1)).unlink()
    assert services.sync_now(now=NOW).sent == 2
    second_ask = _read_bundle(drive, "desktop", 2)
    assert (second_ask.gives_up, second_ask.asks) == (1, {"laptop": 1})

    _sync_until_quiet(machines)
    _assert_equal(machines)


def test_lost_bundle_holding_only_a_send_back_travels_again(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    # Desktop pushes 1 (backup made before it) and laptop receives 1; then desktop loses 1 and
    # restores from before 1 with --give-up, declaring gives_up=1 in its fresh bundle.
    before = services.backup_now(now=NOW)
    make_fiction("Truyện chỉ còn trên laptop")
    assert services.sync_now(now=NOW).sent == 1
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1

    machines.on("desktop")
    (drive / bundle.bundle_file_name("desktop", 1)).unlink()
    machines.restore_desktop(before, give_up=True)
    fresh = services.sync_now(now=NOW).sent
    assert fresh is not None

    # Laptop pulls desktop's declaration and pushes a send-back-only bundle (laptop-000001.age).
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    assert services.sync_now(now=NOW).sent == 1
    send_back = _read_bundle(drive, "laptop", 1)
    assert send_back.changes
    assert send_back.gives_up is None
    assert not send_back.asks

    # Laptop's send-back-only bundle vanishes before desktop pulls it.
    (drive / bundle.bundle_file_name("laptop", 1)).unlink()
    assert services.sync_now(now=NOW).sent == 2
    resent = _read_bundle(drive, "laptop", 2)
    assert resent.gives_up == 1
    assert {item["entity"] for item in resent.changes} >= {ENTRY_ENTITY}

    machines.on("desktop")
    assert services.sync_now(now=NOW).applied == 1
    _assert_equal(machines)


def test_old_file_returning_late_changes_nothing(pair: tuple[TwoMachines, Path]) -> None:
    machines, drive = pair
    story = make_fiction("Truyện đến muộn")
    assert services.sync_now(now=NOW).sent == 1
    first_path = drive / bundle.bundle_file_name("desktop", 1)
    saved = first_path.read_bytes()
    first_path.unlink()

    assert services.sync_now(now=NOW).sent == 2
    machines.on("laptop")
    assert services.sync_now(now=NOW).applied == 1
    expected = snapshot()

    # The vanished file returns after laptop already applied bundle 2.
    first_path.write_bytes(saved)
    for owner in ("laptop", "desktop"):
        machines.on(owner)
        res = services.sync_now(now=NOW)
        assert (res.sent, res.received, res.applied) == (None, 0, 0)
        assert not Conflict.objects.exists()
    assert snapshot() == expected
    assert story.pk


def test_file_in_place_sends_nothing(pair: tuple[TwoMachines, Path]) -> None:
    _machines, drive = pair
    make_fiction("Có sẵn trong thư mục")
    assert services.sync_now(now=NOW).sent == 1
    assert (drive / bundle.bundle_file_name("desktop", 1)).exists()
    assert services.sync_now(now=NOW).sent is None


def test_waiting_outgoing_bundle_is_delivered_byte_for_byte_not_given_up(
    pair: tuple[TwoMachines, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _machines, drive = pair
    make_fiction("Đang chờ gửi")
    real_write = adapters.SyncFolder.write_new

    def fail_once(self: adapters.SyncFolder, name: str, data: bytes) -> None:
        if name == bundle.bundle_file_name("desktop", 1):
            raise OSError("transient Drive error")
        real_write(self, name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters.SyncFolder, "write_new", fail_once)
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=NOW)

    waiting = OutgoingBundle.objects.get()
    assert waiting.sequence == 1
    expected_bytes = bytes(waiting.data)
    assert not (drive / bundle.bundle_file_name("desktop", 1)).exists()

    # Next sync delivers bundle 1 byte for byte and does NOT declare bundle 1 given up.
    assert services.sync_now(now=NOW).sent == 1
    assert not OutgoingBundle.objects.exists()
    assert (drive / bundle.bundle_file_name("desktop", 1)).read_bytes() == expected_bytes
    assert not (drive / bundle.bundle_file_name("desktop", 2)).exists()
    assert not GiveUp.objects.exists()


def test_no_identity_file_declares_nothing_until_next_sync(
    pair: tuple[TwoMachines, Path],
) -> None:
    _machines, drive = pair
    make_fiction("Thư mục chưa tải xong")
    assert services.sync_now(now=NOW).sent == 1
    identity = drive / bundle.machine_file_name("desktop")
    (drive / bundle.bundle_file_name("desktop", 1)).unlink()
    identity.unlink()
    unsent = make_fiction("Thay đổi mới trong lúc thiếu nhận diện")

    # Drive has not filled the folder yet: identity file is rewritten, nothing pushed or declared,
    # and the new edit stays unsent.
    assert services.sync_now(now=NOW).sent is None
    assert identity.exists()
    assert not GiveUp.objects.exists()
    assert SyncChange.objects.filter(entity_id=unsent.pk, sent_at__isnull=True).exists()

    # Next sync finds the identity file there and bundle 1 still absent: declares from 1 and sends
    # the waiting edit too.
    assert services.sync_now(now=NOW).sent == 2
    resent = _read_bundle(drive, "desktop", 2)
    assert resent.gives_up == 1
    assert str(unsent.pk) in {change["id"] for change in resent.changes}
    assert not SyncChange.objects.filter(entity_id=unsent.pk, sent_at__isnull=True).exists()


def test_manual_backup_after_n_delivered_then_n_removed_restored_declares_from_n(
    pair: tuple[TwoMachines, Path],
) -> None:
    machines, drive = pair
    make_fiction("Gói 1 trước khi sao lưu tay")
    assert services.sync_now(now=NOW).sent == 1
    manual = services.backup_now(now=NOW + timedelta(seconds=5))
    assert not OutgoingBundle.objects.exists()

    (drive / bundle.bundle_file_name("desktop", 1)).unlink()
    machines.restore_desktop(manual)

    expected_seq = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == expected_seq
    assert _read_bundle(drive, "desktop", expected_seq).gives_up == 1


@pytest.mark.parametrize("file_present", [False, True])
def test_restore_with_waiting_outgoing_bundle_keeps_existing_declaration(
    pair: tuple[TwoMachines, Path],
    monkeypatch: pytest.MonkeyPatch,
    file_present: bool,
) -> None:
    machines, drive = pair
    make_fiction("Gói 1 có bản chờ")
    real_write = adapters.SyncFolder.write_new

    def fail_delivery(self: adapters.SyncFolder, name: str, data: bytes) -> None:
        if name == bundle.bundle_file_name("desktop", 1):
            raise OSError("stop after push backup")
        real_write(self, name, data)

    with monkeypatch.context() as patch:
        patch.setattr(adapters.SyncFolder, "write_new", fail_delivery)
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=NOW)

    # `backup_for_push` wrote a backup that holds OutgoingBundle(sequence=1).
    backup_name = Machine.objects.get().last_backup_name
    assert backup_name
    waiting_bytes = bytes(OutgoingBundle.objects.get().data)
    OutgoingBundle.objects.all().delete()
    if file_present:
        (drive / bundle.bundle_file_name("desktop", 1)).write_bytes(waiting_bytes)

    machines.restore_desktop(backup_name)
    expected_seq = fresh_sequence(NOW, known=1)
    assert services.sync_now(now=NOW).sent == expected_seq
    expected_gives_up = 2 if file_present else 1
    assert _read_bundle(drive, "desktop", expected_seq).gives_up == expected_gives_up
