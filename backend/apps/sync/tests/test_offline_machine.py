"""What the old database file says before a restore, each state from a real file
(docs/modules/sync.md → Restore without the old database)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from pytest_django.fixtures import Settings

from apps.sync import adapters, services
from apps.sync.adapters import NoMachine, OfflineMachine
from apps.sync.models import Machine, OutgoingBundle, ReceivedBundle
from apps.sync.tests.damage import (
    MACHINE_TABLE,
    OUTGOING_INDEXES,
    OUTGOING_TABLE,
    RECEIVED_INDEXES,
    RECEIVED_TABLE,
    cut_off_while_writing,
    execute,
    held_without_sharing,
    overwrite_pages,
    save_test_db,
    writes_lost,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET

pytestmark = pytest.mark.django_db(transaction=True)

WAITING = b"w" * 40_000
ABSURD = 2**63 - 2  # fits a column of SQLite, not the number after it


@pytest.fixture
def live(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Path:
    """A database file whose machine sent bundle 3, took back its own up to 7 and still has
    bundle 3 waiting."""
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    keys.set(SECRET)
    services.set_machine_name("desktop")
    Machine.objects.update(sequence=3)
    for machine, number in (("desktop", 6), ("desktop", 7), ("laptop", 9)):
        ReceivedBundle.objects.create(machine=machine, sequence=number, received_at=NOW)
    OutgoingBundle.objects.create(sequence=3, data=WAITING, created_at=NOW)
    path = tmp_path / "data" / "vault.sqlite3"
    save_test_db(path)
    return path


def _known() -> OfflineMachine:
    found = adapters.offline_machine()
    assert isinstance(found, OfflineMachine)
    assert found.owner == ("desktop", Machine.objects.get().machine_id)
    return found


def test_a_whole_file_gives_the_machine_its_numbers_and_the_waiting_bundle(live: Path) -> None:
    before = live.read_bytes()
    found = _known()
    assert (found.sequence, found.outgoing) == (7, (3, WAITING))
    assert not found.is_outgoing_damaged
    assert live.read_bytes() == before


@pytest.mark.parametrize("state", ["missing", "empty", "no table", "no row"])
def test_no_file_or_no_machine_in_it_is_none(live: Path, state: str) -> None:
    if state == "missing":
        live.unlink()
    elif state == "empty":
        live.write_bytes(b"")
    elif state == "no table":
        execute(live, "DROP TABLE sync_machine")
    else:
        execute(live, "DELETE FROM sync_machine")
    assert adapters.offline_machine() is NoMachine.NONE


@pytest.mark.parametrize(
    "state", ["two rows", "bad id", "bad name", "garbage", "garbage with a wal", "machine page"]
)
def test_a_file_that_cannot_name_one_machine_is_damaged(live: Path, state: str) -> None:
    if state == "two rows":
        Machine.objects.create(name="laptop")
        save_test_db(live)
    elif state == "bad id":
        execute(live, "UPDATE sync_machine SET machine_id = 'not an id'")
    elif state == "bad name":
        execute(live, "UPDATE sync_machine SET name = CAST(? AS TEXT)", b"desk\xff\xfe")
    elif state == "machine page":
        overwrite_pages(live, MACHINE_TABLE)
    else:
        live.write_bytes(b"not a database " * 500)
        if state == "garbage with a wal":
            live.with_name(live.name + "-wal").write_bytes(b"")
    before = live.read_bytes()
    assert adapters.offline_machine() is NoMachine.DAMAGED
    assert live.read_bytes() == before


def test_the_first_pages_overwritten_is_damaged(live: Path) -> None:
    with live.open("r+b") as file:
        file.write(b"\xff" * 3 * 4096)
    assert adapters.offline_machine() is NoMachine.DAMAGED


@pytest.mark.parametrize(
    ("damaged", "sequence"),
    [
        ((RECEIVED_TABLE,), 7),
        ((RECEIVED_INDEXES,), 7),
        ((RECEIVED_TABLE, RECEIVED_INDEXES), 3),  # only the machine row still tells one
    ],
    ids=["table", "indexes", "both"],
)
def test_damage_in_the_received_bundles_keeps_the_machine_and_every_readable_number(
    live: Path, damaged: tuple[str, ...], sequence: int
) -> None:
    overwrite_pages(live, *damaged)
    found = _known()
    assert found.sequence == sequence
    assert found.outgoing == (3, WAITING)


@pytest.mark.parametrize("lost", [RECEIVED_INDEXES, RECEIVED_TABLE], ids=["indexes", "table"])
def test_a_number_that_only_the_table_or_only_the_index_still_has_counts(
    live: Path, lost: str
) -> None:
    """A write that never reached the disk is no error: each side is asked."""
    with writes_lost(live, lost):
        execute(
            live,
            "INSERT INTO sync_receivedbundle (id, machine, sequence, received_at) "
            "VALUES (?, 'desktop', 8, ?)",
            uuid4().hex,
            NOW.isoformat(),
        )
    assert _known().sequence == 8


@pytest.mark.parametrize("damaged", [OUTGOING_TABLE, f"{OUTGOING_TABLE} OR {OUTGOING_INDEXES}"])
def test_damage_in_the_waiting_bundle_keeps_the_machine_and_says_so(
    live: Path, damaged: str
) -> None:
    overwrite_pages(live, damaged)
    found = _known()
    assert (found.sequence, found.outgoing, found.is_outgoing_damaged) == (7, None, True)
    assert found.waiting_number == 3  # without its row: the last one sent


def test_a_damaged_table_whose_whole_index_lists_nothing_has_no_waiting_bundle(live: Path) -> None:
    """The usual state: nothing waits, and one bad page is all of the table."""
    execute(live, "DELETE FROM sync_outgoingbundle")
    overwrite_pages(live, OUTGOING_TABLE)
    found = _known()
    assert (found.sequence, found.outgoing, found.is_outgoing_damaged) == (7, None, False)
    assert (found.waiting_number, found.is_waiting_number_read) == (0, False)


def test_a_damaged_table_and_index_only_guess_the_number(live: Path) -> None:
    execute(live, "DELETE FROM sync_outgoingbundle")
    overwrite_pages(live, OUTGOING_TABLE, OUTGOING_INDEXES)
    found = _known()
    assert (found.outgoing, found.is_outgoing_damaged) == (None, True)
    assert (found.waiting_number, found.is_waiting_number_read) == (3, False)


def test_a_row_of_the_table_counts_when_its_bundle_is_damaged_and_the_index_lacks_it(
    live: Path,
) -> None:
    execute(live, "DELETE FROM sync_outgoingbundle")
    with writes_lost(live, OUTGOING_INDEXES):
        execute(
            live,
            "INSERT INTO sync_outgoingbundle (sequence, data, created_at) VALUES (8, ?, ?)",
            WAITING,
            NOW.isoformat(),
        )
    _break_overflow_pages(live)
    found = _known()
    assert (found.outgoing, found.is_outgoing_damaged) == (None, True)
    assert (found.waiting_number, found.is_waiting_number_read) == (8, True)


def _break_overflow_pages(path: Path) -> None:
    """The pages that hold only the bundle's bytes start with the number of the next one: now
    of no page at all. The row's own page stays whole."""
    data = path.read_bytes()
    starts = [
        at for at in range(0, len(data), 4096) if data[at + 4 : at + 4096] == WAITING[: 4096 - 4]
    ]
    assert starts
    with path.open("r+b") as file:
        for start in starts:
            file.seek(start)
            file.write(b"\xff" * 4)


def test_a_damaged_index_does_not_lose_a_waiting_bundle_the_table_still_has(live: Path) -> None:
    overwrite_pages(live, OUTGOING_INDEXES)
    found = _known()
    assert (found.outgoing, found.is_outgoing_damaged) == ((3, WAITING), False)


def test_a_waiting_bundle_that_only_the_index_still_has_is_damaged(live: Path) -> None:
    execute(live, "DELETE FROM sync_outgoingbundle")
    with writes_lost(live, OUTGOING_TABLE):
        execute(
            live,
            "INSERT INTO sync_outgoingbundle (sequence, data, created_at) VALUES (8, ?, ?)",
            b"w",
            NOW.isoformat(),
        )
    found = _known()
    assert (found.outgoing, found.is_outgoing_damaged) == (None, True)
    assert (found.sequence, found.waiting_number) == (8, 8)


def test_the_number_of_a_damaged_waiting_bundle_still_counts(live: Path) -> None:
    execute(live, "UPDATE sync_outgoingbundle SET sequence = 8")
    overwrite_pages(live, OUTGOING_TABLE)
    found = _known()
    assert (found.sequence, found.waiting_number, found.is_waiting_number_read) == (8, 8, True)


def test_a_waiting_bundle_that_is_not_bytes_is_damaged(live: Path) -> None:
    execute(live, "UPDATE sync_outgoingbundle SET data = 12")
    found = _known()
    assert (found.outgoing, found.is_outgoing_damaged) == (None, True)


@pytest.mark.parametrize("number", [ABSURD, 2**31, -5, "text"])
def test_a_number_no_bundle_can_have_is_not_read(live: Path, number: object) -> None:
    execute(live, "DELETE FROM sync_receivedbundle WHERE sequence = 6")
    _set_number(live, "UPDATE sync_receivedbundle SET sequence = ?", number)
    _set_number(live, "UPDATE sync_machine SET sequence = ?", number)
    found = _known()
    assert (found.sequence, found.outgoing) == (3, (3, WAITING))  # the waiting row still tells
    _set_number(live, "UPDATE sync_outgoingbundle SET sequence = ?", number)
    found = _known()
    assert (found.sequence, found.outgoing, found.is_outgoing_damaged) == (0, None, True)


def _set_number(path: Path, sql: str, number: object) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA ignore_check_constraints = ON")
        db.execute(sql, [number])


def test_a_machine_that_never_sent_is_known(live: Path) -> None:
    for sql in (
        "UPDATE sync_machine SET sequence = 0",
        "DELETE FROM sync_receivedbundle",
        "DELETE FROM sync_outgoingbundle",
    ):
        execute(live, sql)
    found = _known()
    assert (found.sequence, found.outgoing, found.is_outgoing_damaged) == (0, None, False)


def test_a_write_cut_off_is_taken_back_before_the_machine_is_read(live: Path) -> None:
    cut_off_while_writing(live)
    before = {path.name: path.read_bytes() for path in live.parent.iterdir()}
    assert set(before) == {live.name, f"{live.name}-journal"}
    assert b"half-written" in before[live.name]
    found = _known()
    assert (found.sequence, found.outgoing) == (7, (3, WAITING))
    assert adapters.live_database() is adapters.LiveDatabase.WHOLE
    # Taken back in a copy: the files of the owner stay as they were.
    assert {path.name: path.read_bytes() for path in live.parent.iterdir()} == before


@pytest.mark.parametrize("suffix", ["", "-journal", "-wal", "-shm"])
def test_a_file_another_program_holds_is_locked_never_damaged(live: Path, suffix: str) -> None:
    held = live.with_name(live.name + suffix)
    if suffix:
        held.write_bytes(b"")
    with held_without_sharing(held):
        assert adapters.offline_machine() is NoMachine.LOCKED
    assert isinstance(adapters.offline_machine(), OfflineMachine)


def test_a_held_wal_without_its_database_is_locked_too(live: Path) -> None:
    live.unlink()
    wal = live.with_name(live.name + "-wal")
    wal.write_bytes(b"")
    with held_without_sharing(wal):
        assert adapters.offline_machine() is NoMachine.LOCKED


def test_anything_else_that_cannot_be_read_is_locked(live: Path) -> None:
    live.unlink()
    live.mkdir()
    assert adapters.offline_machine() is NoMachine.LOCKED


def test_an_sqlite_error_that_is_not_damage_is_locked(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Judged by the code: the text of a busy file may say anything."""

    def busy(*args: object, **kwargs: object) -> sqlite3.Connection:
        error = sqlite3.OperationalError("database disk image is malformed")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    monkeypatch.setattr(sqlite3, "connect", busy)
    assert adapters.offline_machine() is NoMachine.LOCKED
