"""Pull: the other machine's bundles, in order, checked and recorded as received, never
applied (docs/modules/sync.md → Slice 3).

Two databases are out of reach in one process, so these tests play "laptop" by writing
its files with the bundle functions into the same temporary folder."""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.people.tests.factories import make_account
from apps.sync import adapters, bundle, selectors, services
from apps.sync.models import (
    Conflict,
    OutgoingBundle,
    ProblemKind,
    ReceivedBundle,
    SeenBundle,
    SyncProblem,
)
from apps.sync.services.transfer import OtherMachinePassphrase
from apps.sync.tests.fakes import FakeCipher, FakeKeys
from apps.sync.tests.laptop import forget, item, record_now, with_rev
from apps.vault.models import ENTRY_ENTITY, Entry, SyncChange
from shared.ids import new_id
from shared.plain_json import encode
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


def _laptop_bundle(
    drive: Path, sequence: int, *items: dict[str, Any], gives_up: int | None = None
) -> Path:
    _laptop_writes(drive)
    path = drive / bundle.bundle_file_name("laptop", sequence)
    path.write_bytes(
        bundle.make_bundle(
            items, machine="laptop", sequence=sequence, now=NOW, secret=SECRET, gives_up=gives_up
        )
    )
    return path


def _rated(entry_id: UUID, base: UUID, rating: int) -> dict[str, Any]:
    record = record_now(ENTRY_ENTITY, entry_id)
    assert record is not None
    record["entry"]["rating"] = rating
    rev = new_id()
    return item(ENTRY_ENTITY, entry_id, base=base, rev=rev, record=with_rev(record, rev))


class CountingCipher(FakeCipher):
    """Counts the bundles it opens, or tries to; machine identity files do not count."""

    def __init__(self) -> None:
        self.bundles = 0

    def decrypt(self, data: bytes, secret: str) -> bytes:
        # The body is readable in the fake file, so a bundle counts even when it cannot open.
        try:
            payload = json.loads(gzip.decompress(data[len(self.HEADER) + 32 :]))
        except OSError, EOFError, ValueError:
            payload = {}
        self.bundles += payload.get("format") == bundle.FORMAT
        return super().decrypt(data, secret)

    def taken(self) -> int:
        """How many bundles were opened since the last call."""
        count, self.bundles = self.bundles, 0
        return count


@pytest.fixture
def opened(drive: Path, monkeypatch: pytest.MonkeyPatch) -> CountingCipher:
    counter = CountingCipher()
    monkeypatch.setattr(adapters, "cipher", counter)
    return counter


def _seen() -> list[int]:
    return list(SeenBundle.objects.order_by("sequence").values_list("sequence", flat=True))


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


# --- files past a gap ---------------------------------------------------------------


@pytest.mark.django_db
def test_a_filled_gap_applies_both_bundles_in_order(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    story = make_fiction("Truyện đến bù gói hai")
    second = _rated(story.pk, story.rev, 7)
    third = _rated(story.pk, second["rev"], 8)
    _laptop_bundle(drive, 1)
    _laptop_bundle(drive, 3, third)
    assert services.pull(now=NOW) == 1
    assert _seen() == [3]

    _laptop_bundle(drive, 2, second)
    assert services.pull(now=NOW) == 2
    assert _seen() == []
    assert services.apply_received(now=NOW) == 3
    assert not Conflict.objects.exists()
    assert _problem() is None
    here = Entry.objects.get(pk=story.pk)
    assert (here.rating, here.rev) == (8, third["rev"])


@pytest.mark.django_db
def test_a_record_seen_past_a_gap_makes_no_false_conflict(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    holder = make_account("Kênh giữ ID", handle="kenh_giu", external_id="acc-x")
    assert services.push(now=NOW) == 1
    freed = record_now(ENTRY_ENTITY, holder.pk)
    assert freed is not None
    freed["module"]["row"]["external_id"] = None
    freed_rev = new_id()

    # The laptop gives the freed id to a new account in bundle 3, then edits it in bundle 4.
    account = make_account("Kênh A", handle="kenh_a", external_id="acc-temp")
    created = record_now(ENTRY_ENTITY, account.pk)
    assert created is not None
    created["module"]["row"]["external_id"] = "acc-x"
    edited_rev = new_id()
    edited = with_rev(json.loads(json.dumps(created, default=encode)), edited_rev)
    edited["entry"]["rating"] = 8
    forget(account.pk)

    freeing = item(
        ENTRY_ENTITY, holder.pk, base=holder.rev, rev=freed_rev, record=with_rev(freed, freed_rev)
    )
    _laptop_bundle(drive, 1, freeing)
    _laptop_bundle(
        drive, 3, item(ENTRY_ENTITY, account.pk, base=None, rev=account.rev, record=created)
    )
    assert services.pull(now=NOW) == 1  # the id is still taken here while bundle 3 is seen
    assert services.apply_received(now=NOW) == 1

    _laptop_bundle(drive, 2)
    _laptop_bundle(
        drive, 4, item(ENTRY_ENTITY, account.pk, base=account.rev, rev=edited_rev, record=edited)
    )
    assert services.pull(now=NOW) == 3
    assert services.apply_received(now=NOW) == 3
    assert not Conflict.objects.exists()
    here = Entry.objects.get(pk=account.pk)
    assert (here.rev, here.rating) == (edited_rev, 8)
    assert not SyncChange.objects.filter(entity_id=account.pk, sent_at__isnull=True).exists()


@pytest.mark.django_db
def test_a_second_pull_opens_no_unchanged_file_and_finds_the_closing_bundle(
    keys: FakeKeys, drive: Path, opened: CountingCipher
) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 3)
    assert services.pull(now=NOW) == 1
    assert opened.taken() == 2
    assert services.pull(now=NOW) == 0
    assert opened.taken() == 0

    _laptop_bundle(drive, 4, gives_up=2)
    assert services.pull(now=NOW) == 1
    assert opened.taken() == 1  # only bundle 4
    assert _received() == [1, 4]
    assert _seen() == []


@pytest.mark.django_db
def test_a_changed_file_past_a_gap_is_opened_again(
    keys: FakeKeys, drive: Path, opened: CountingCipher
) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 3)
    services.pull(now=NOW)
    before = SeenBundle.objects.get(sequence=3)
    opened.taken()

    _laptop_bundle(drive, 3, gives_up=2)  # the same number, now with other content
    assert services.pull(now=NOW) == 1
    assert opened.taken() == 1
    assert before.gives_up is None
    assert _received() == [1, 3]
    assert _seen() == []


@pytest.mark.django_db
def test_a_seen_give_up_is_opened_again_once_the_gap_reaches_it(
    keys: FakeKeys, drive: Path, opened: CountingCipher
) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1)
    _laptop_bundle(drive, 4, gives_up=3)  # 2 and 3 are missing: it does not close a gap at 2
    assert services.pull(now=NOW) == 1
    assert opened.taken() == 2
    assert SeenBundle.objects.get(sequence=4).gives_up == 3
    assert services.pull(now=NOW) == 0
    assert opened.taken() == 0

    _laptop_writes(drive, 2)
    assert services.pull(now=NOW) == 2
    assert opened.taken() == 2  # bundles 2 and 4
    assert _received() == [1, 2, 4]
    assert _seen() == []


@pytest.mark.django_db
def test_a_seen_file_that_vanished_still_counts_as_a_gap(keys: FakeKeys, drive: Path) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 3)
    services.pull(now=NOW)
    (drive / "laptop-000003.age").unlink()
    assert services.pull(now=NOW) == 0
    assert _problem() == (ProblemKind.GAP, 2)

    _laptop_writes(drive, 2)
    assert services.pull(now=NOW) == 1
    assert _problem() == (ProblemKind.GAP, 3)
    [shown] = selectors.machine_status(mode=PrivacyMode.PRIVATE).problems
    assert "gói số 3" in shown.message
    assert shown.ask_sequence == 3

    services.ask_resend(machine="laptop", sequence=3, now=NOW)
    _laptop_bundle(drive, 4, gives_up=3)
    assert services.pull(now=NOW) == 1
    assert _problem() is None
    assert _seen() == []


@pytest.mark.django_db
def test_a_gap_stays_shown_when_every_file_of_the_machine_vanished(
    keys: FakeKeys, drive: Path
) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 3)
    services.pull(now=NOW)
    for path in list(drive.glob("laptop*")):
        path.unlink()
    SyncProblem.objects.all().delete()
    assert services.pull(now=NOW) == 0
    assert _problem() == (ProblemKind.GAP, 2)


@pytest.mark.django_db
@pytest.mark.parametrize("vanished", [True, False])
def test_an_app_that_dies_before_the_closing_receipt_still_knows_of_the_gap(
    keys: FakeKeys, drive: Path, vanished: bool
) -> None:
    _set_up(keys)
    story = make_fiction("Truyện trong gói chờ")
    fifth = _rated(story.pk, story.rev, 5)
    _laptop_writes(drive, 1, 2, 3, 4)
    _laptop_bundle(drive, 5, fifth)
    assert services.pull(now=NOW) == 5
    closing = _laptop_bundle(drive, 100, gives_up=5)

    class AppDied(Exception):
        pass

    def die_at_the_receipt(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: dict[str, Any]
    ) -> Any:
        if sql.startswith('INSERT INTO "sync_receivedbundle"'):
            raise AppDied
        return execute(sql, params, many, context)

    with connection.execute_wrapper(die_at_the_receipt), pytest.raises(AppDied):
        services.pull(now=NOW)
    assert Entry.objects.get(pk=story.pk).rev == fifth["rev"]  # 5 applied before the end
    assert _received() == [1, 2, 3, 4, 5]

    if vanished:
        closing.unlink()
        assert services.pull(now=NOW) == 0
        assert _problem() == (ProblemKind.GAP, 6)
    else:
        assert services.pull(now=NOW) == 1
        assert _received() == [1, 2, 3, 4, 5, 100]
        assert _problem() is None
        assert _seen() == []


@pytest.mark.django_db
def test_unreadable_files_past_an_unreadable_bundle_are_not_remembered(
    keys: FakeKeys, drive: Path
) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 4)
    for sequence in (2, 3, 5):
        (drive / bundle.bundle_file_name("laptop", sequence)).write_bytes(b"damaged")
    assert services.pull(now=NOW) == 1
    assert _problem() == (ProblemKind.UNREADABLE, 2)
    assert _seen() == [4]


@pytest.mark.django_db
def test_a_receipt_written_while_a_file_is_read_leaves_no_seen_row(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_up(keys)
    _laptop_writes(drive, 1, 3)

    class RacingFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            data = super().read(name)
            if name == "laptop-000003.age":
                ReceivedBundle.objects.get_or_create(
                    machine="laptop", sequence=3, defaults={"received_at": NOW}
                )
            return data

    monkeypatch.setattr(adapters, "sync_folder", lambda: RacingFolder(drive))
    assert services.pull(now=NOW) == 1
    assert _seen() == []


@pytest.mark.django_db
@pytest.mark.parametrize("why", ["peer identity", "other passphrase", "own identity", "read-only"])
def test_nothing_is_opened_ahead_without_a_gap(
    keys: FakeKeys,
    drive: Path,
    opened: CountingCipher,
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    _set_up(keys)
    make_fiction("Truyện máy này")
    assert services.push(now=NOW) == 1
    other = "một passphrase hoàn toàn khác" if why == "other passphrase" else SECRET
    _laptop_writes(drive, 1, 2, secret=other)
    expected: type[Exception] | None = None
    if why == "peer identity":
        (drive / "laptop.machine.age").write_bytes(b"damaged")
    elif why == "own identity":
        (drive / "desktop.machine.age").write_bytes(b"damaged")
        expected = services.PassphraseChanged
    elif why == "read-only":
        OutgoingBundle.objects.create(sequence=2, data=b"waiting", created_at=NOW)

        class ReadOnlyFolder(adapters.SyncFolder):
            def write_new(self, name: str, data: bytes) -> None:
                raise PermissionError("read-only folder")

        monkeypatch.setattr(adapters, "sync_folder", lambda: ReadOnlyFolder(drive))
        expected = services.SyncFolderFailed
    opened.taken()

    if expected is None:
        assert services.sync_now(now=NOW).received == 0
        assert _problem() == (ProblemKind.OTHER_PASSPHRASE, None)
    else:
        with pytest.raises(expected):
            services.sync_now(now=NOW)
    assert opened.taken() == 0
    assert _seen() == []
    assert _received() == []


@pytest.mark.django_db
def test_an_unknown_peer_identity_stops_the_first_sync_and_opens_nothing(
    keys: FakeKeys, drive: Path, opened: CountingCipher
) -> None:
    """Before this machine has its own identity file, a damaged one there stops the sync."""
    _set_up(keys)
    _laptop_writes(drive, 1)
    (drive / "laptop.machine.age").write_bytes(b"damaged")
    with pytest.raises(OtherMachinePassphrase):
        services.sync_now(now=NOW)
    assert _problem() == (ProblemKind.OTHER_PASSPHRASE, None)
    assert opened.taken() == 0
    assert _seen() == []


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
