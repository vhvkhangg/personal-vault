"""Push: this machine's waiting changes become one bundle in the sync folder
(docs/modules/sync.md → Slice 3)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import bundle, records, services
from apps.sync.models import Machine, ProblemKind, SyncProblem
from apps.sync.tests.fakes import FakeKeys, key_at
from apps.sync.tests.laptop import SECRET
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.plain_json import encode

NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)


def _set_up(keys: FakeKeys, name: str = "desktop") -> Machine:
    keys.set(SECRET)
    return services.set_machine_name(name)


def _bundles(drive: Path) -> list[str]:
    return sorted(
        p.name for p in drive.iterdir() if p.name.endswith(".age") and ".machine" not in p.name
    )


def _unsent() -> int:
    return SyncChange.objects.filter(sent_at__isnull=True).count()


@pytest.mark.django_db
def test_nothing_waiting_writes_no_bundle(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    assert services.push(now=NOW) is None
    assert _bundles(drive) == []
    assert Machine.objects.get().sequence == 0


@pytest.mark.django_db
def test_push_writes_the_waiting_changes_as_one_bundle(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    make_fiction("Truyện CANARY-PRIVATE")
    _, expected = records.unsent_items()
    assert services.push(now=NOW) == 1
    assert _bundles(drive) == ["desktop-000001.age"]
    sent = bundle.read_bundle((drive / "desktop-000001.age").read_bytes(), secret=SECRET)
    assert (sent.machine, sent.sequence) == ("desktop", 1)
    assert sent.changes == json.loads(json.dumps(expected, default=encode))
    for path in drive.iterdir():  # the bundle, the machine file, no temporary file left
        assert path.read_bytes().startswith(b"age-encryption.org/v1\n")
    assert sorted(p.name for p in drive.iterdir()) == ["desktop-000001.age", "desktop.machine.age"]
    assert _unsent() == 0
    machine = Machine.objects.get()
    assert (machine.sequence, machine.last_push_at) == (1, NOW)
    assert SyncChange.objects.filter(sent_at=NOW).count() == SyncChange.objects.count()
    assert set(SyncChange.objects.values_list("bundle", flat=True)) == {1}


@pytest.mark.django_db
def test_push_uses_the_given_time_without_raising_it(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    make_fiction("Một CANARY-PRIVATE")
    assert services.push(now=NOW) == 1
    sent = bundle.read_bundle((drive / "desktop-000001.age").read_bytes(), secret=SECRET)
    assert sent.created_at == NOW.isoformat()


@pytest.mark.django_db
def test_numbers_follow_on(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    make_fiction("Một")
    services.push(now=NOW)
    make_fiction("Hai")
    assert services.push(now=NOW + timedelta(minutes=1)) == 2
    assert _bundles(drive) == ["desktop-000001.age", "desktop-000002.age"]


def _write_own_identity(drive: Path) -> None:
    machine = Machine.objects.get()
    drive.mkdir(parents=True, exist_ok=True)
    (drive / bundle.machine_file_name(machine.name)).write_bytes(
        bundle.make_machine_file(machine=machine.name, machine_id=machine.machine_id, secret=SECRET)
    )


@pytest.mark.django_db
def test_a_file_left_by_a_crash_is_never_overwritten(keys: FakeKeys, drive: Path) -> None:
    """A crash after writing bundle 1 but before marking its changes sent: the file is
    there, the changes still wait. The next push sends them again as bundle 2."""
    _set_up(keys)
    make_fiction("Một")
    _write_own_identity(drive)
    (drive / "desktop-000001.age").write_bytes(b"left by a crash")
    assert services.push(now=NOW) == 2
    assert (drive / "desktop-000001.age").read_bytes() == b"left by a crash"
    assert _unsent() == 0


@pytest.mark.django_db
def test_receiving_an_own_bundle_stamps_its_outbox_number(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    story = make_fiction()
    _, items = records.unsent_items()
    _write_own_identity(drive)
    sealed = bundle.make_bundle(items, machine="desktop", sequence=1, now=NOW, secret=SECRET)
    (drive / "desktop-000001.age").write_bytes(sealed)
    assert services.sync_now(now=NOW).sent is None
    assert set(SyncChange.objects.filter(entity_id=story.pk).values_list("bundle", flat=True)) == {
        1
    }


@pytest.mark.django_db
def test_changes_stay_waiting_when_the_file_cannot_be_written(
    keys: FakeKeys, tmp_path: Path, settings: Settings
) -> None:
    _set_up(keys)
    make_fiction("Một")
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the folder should be", encoding="utf-8")
    settings.SYNC_DIR = blocked
    with pytest.raises(services.SyncFolderFailed):
        services.push(now=NOW)
    assert _unsent() > 0
    assert Machine.objects.get().sequence == 0


@pytest.mark.django_db
def test_only_the_changes_read_for_the_bundle_are_marked_sent() -> None:
    """More than one chunk of ids, and a change written after the read stays unsent."""
    for _ in range(505):  # past one chunk of 500 ids
        vault.record_change("vault.tag", uuid4(), base_rev=None, rev=uuid4())
    sealed, _ = records.unsent_items()
    late = SyncChange.objects.create(entity="vault.tag", entity_id=uuid4(), rev=uuid4())
    vault.mark_sent(sealed, at=NOW, bundle=1)
    assert SyncChange.objects.filter(sent_at=NOW).count() == len(sealed)
    assert list(SyncChange.objects.filter(sent_at__isnull=True)) == [late]


@pytest.mark.django_db
def test_sync_needs_a_name_a_key_and_a_folder(
    keys: FakeKeys, drive: Path, settings: Settings
) -> None:
    with pytest.raises(services.NotSetUp):
        services.push(now=NOW)
    services.set_machine_name("desktop")
    with pytest.raises(services.NotSetUp):  # no key yet
        services.push(now=NOW)
    keys.set(SECRET)
    settings.SYNC_DIR = None
    with pytest.raises(services.NoSyncFolder):
        services.push(now=NOW)


@pytest.mark.django_db
def test_the_first_sync_leaves_this_machines_sealed_id(keys: FakeKeys, drive: Path) -> None:
    machine = _set_up(keys)
    services.push(now=NOW)
    data = (drive / "desktop.machine.age").read_bytes()
    assert bundle.read_machine_file(data, secret=SECRET) == ("desktop", machine.machine_id)


@pytest.mark.django_db
def test_a_second_machine_with_the_same_name_is_refused(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    make_fiction("Một")
    drive.mkdir(parents=True)
    other = bundle.make_machine_file(machine="desktop", machine_id=uuid4(), secret=SECRET)
    (drive / "desktop.machine.age").write_bytes(other)
    with pytest.raises(services.SameMachineName):
        services.push(now=NOW)
    assert _bundles(drive) == []
    assert _unsent() > 0


@pytest.mark.django_db
def test_a_missing_own_key_is_not_taken_for_another_machine(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    services.push(now=NOW)  # this machine's id file, sealed with SECRET
    for path in drive.parent.glob("PV-Chia-khoa*.txt"):
        path.unlink()
    keys.set(key_at(5))
    with pytest.raises(services.PassphraseChanged):
        services.sync_now(now=NOW)
    problem = SyncProblem.objects.get()
    assert (problem.machine, problem.kind) == ("desktop", ProblemKind.OWN_PASSPHRASE)
    keys.set(SECRET)  # the old key restored
    services.sync_now(now=NOW)
    assert not SyncProblem.objects.exists()
