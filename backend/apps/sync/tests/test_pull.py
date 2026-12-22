"""Pull: the other machine's bundles, in order, checked and recorded as received, never
applied (docs/modules/sync.md → Slice 3).

Two databases are out of reach in one process, so these tests play "laptop" by writing
its files with the bundle functions into the same temporary folder."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pytest_django.fixtures import Settings

from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.tests.fakes import FakeKeys
from shared.privacy import PrivacyMode

SECRET = "pv1-20261201090000-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)


def _set_up(keys: FakeKeys) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")


def _laptop_writes(drive: Path, *sequences: int, secret: str = SECRET) -> None:
    drive.mkdir(parents=True, exist_ok=True)
    machine_file = drive / "laptop.machine.age"
    if not machine_file.exists():
        machine_file.write_bytes(
            bundle.make_machine_file(machine="laptop", machine_id=uuid4(), secret=secret)
        )
    for sequence in sequences:
        data = bundle.make_bundle([], machine="laptop", sequence=sequence, now=NOW, secret=secret)
        (drive / bundle.bundle_file_name("laptop", sequence)).write_bytes(data)


def _received(machine: str = "laptop") -> list[int]:
    rows = ReceivedBundle.objects.filter(machine=machine).order_by("sequence")
    return list(rows.values_list("sequence", flat=True))


def _problem(machine: str = "laptop") -> tuple[str, int | None] | None:
    problem = SyncProblem.objects.filter(machine=machine).first()
    return None if problem is None else (problem.kind, problem.sequence)


def _sealed(payload: dict[str, Any]) -> bytes:
    return adapters.seal(gzip.compress(json.dumps(payload).encode("utf-8")), SECRET)


@pytest.mark.django_db
def test_bundles_are_received_in_order_and_not_applied(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 2)
    assert services.pull(now=NOW) == 2
    assert _received() == [1, 2]
    assert not ReceivedBundle.objects.filter(applied_at__isnull=False).exists()
    assert _problem() is None


@pytest.mark.django_db
def test_a_bundle_already_received_is_skipped(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1)
    services.pull(now=NOW)
    assert services.pull(now=NOW) == 0
    assert _received() == [1]


@pytest.mark.django_db
def test_a_gap_waits_and_is_shown_then_continues(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 3)  # Drive has not delivered 2 yet
    assert services.pull(now=NOW) == 1
    assert _received() == [1]
    assert _problem() == (ProblemKind.GAP, 2)
    assert "gói số 2" in selectors.machine_status(mode=PrivacyMode.PRIVATE).problems[0].message
    _laptop_writes(drive, 2)
    assert services.pull(now=NOW) == 2
    assert _received() == [1, 2, 3]
    assert _problem() is None


@pytest.mark.django_db
def test_an_unreadable_bundle_stops_that_machine(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive, 2)
    (drive / "laptop-000001.age").write_bytes(b"half downloaded")
    assert services.pull(now=NOW) == 0
    assert _problem() == (ProblemKind.UNREADABLE, 1)
    assert _received() == []
    _laptop_writes(drive, 1)  # Drive finishes the download
    assert services.pull(now=NOW) == 2
    assert _problem() is None


@pytest.mark.django_db
def test_another_passphrase_is_named_and_nothing_is_received(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, secret="một passphrase hoàn toàn khác")
    assert services.pull(now=NOW) == 0
    assert _problem() == (ProblemKind.OTHER_PASSPHRASE, None)
    assert _received() == []


@pytest.mark.django_db
def test_a_bundle_from_a_newer_app_waits_for_an_update(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive)
    payload = {"format": bundle.FORMAT, "version": bundle.VERSION, "machine": "laptop",
               "sequence": 1, "created_at": NOW.isoformat(), "changes": [],
               "gives_up": None, "asks": {},
               "schema": {"vault": "9999_from_the_future"}}  # fmt: skip
    (drive / "laptop-000001.age").write_bytes(_sealed(payload))
    assert services.pull(now=NOW) == 0
    assert _problem() == (ProblemKind.NEWER_APP, 1)


@pytest.mark.django_db
def test_a_bundle_under_the_wrong_name_is_refused(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive, 2)
    (drive / "laptop-000002.age").rename(drive / "laptop-000001.age")  # holds number 2
    assert services.pull(now=NOW) == 0
    assert _problem() == (ProblemKind.UNKNOWN_FORMAT, 1)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "name",
    ["notes.txt", "laptop-1.age", "laptop-0000001.age", "Laptop-000001.age",
     "laptop-000001 (1).age", ".laptop-000001.age.tmp", "laptop.machine (1).age"],
)  # fmt: skip
def test_other_file_names_are_never_opened(keys: FakeKeys, drive: Path, name: str) -> None:
    _set_up(keys)
    drive.mkdir(parents=True)
    (drive / name).write_bytes(b"not ours")
    assert services.pull(now=NOW) == 0
    assert not SyncProblem.objects.exists()


@pytest.mark.django_db
def test_this_machines_own_bundles_are_not_received(keys: FakeKeys, drive: Path) -> None:
    from apps.fiction.tests.factories import make_fiction

    _set_up(keys)
    make_fiction("Một")
    services.push(now=NOW)
    assert services.pull(now=NOW) == 0
    assert not ReceivedBundle.objects.exists()


@pytest.mark.django_db
def test_sync_now_pushes_then_pulls_and_clears_old_problems(keys: FakeKeys, drive: Path) -> None:
    from apps.fiction.tests.factories import make_fiction

    _set_up(keys)
    make_fiction("Một")
    _laptop_writes(drive, 1)
    SyncProblem.objects.create(machine="desktop", kind=ProblemKind.FOLDER, seen_at=NOW)
    result = services.sync_now(now=NOW)
    assert (result.sent, result.received) == (1, 1)
    assert not SyncProblem.objects.exists()


@pytest.mark.django_db
def test_sync_now_records_a_same_name_problem(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    drive.mkdir(parents=True)
    other = bundle.make_machine_file(machine="desktop", machine_id=uuid4(), secret=SECRET)
    (drive / "desktop.machine.age").write_bytes(other)
    with pytest.raises(services.SameMachineName):
        services.sync_now(now=NOW)
    assert _problem("desktop") == (ProblemKind.SAME_NAME, None)


@pytest.mark.django_db
def test_sync_now_records_a_folder_problem(
    keys: FakeKeys, tmp_path: Path, settings: Settings
) -> None:
    _set_up(keys)
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the folder should be", encoding="utf-8")
    settings.SYNC_DIR = blocked
    with pytest.raises(services.SyncFolderFailed):
        services.sync_now(now=NOW)
    assert _problem("desktop") == (ProblemKind.FOLDER, None)
