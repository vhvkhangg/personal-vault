"""Opening one of this machine's backups (docs/modules/sync.md → Looking into a backup (S9a)), with
a fake reader in place of the child process; the real one: `test_open_backup_process`."""

from __future__ import annotations

import gc
import json
import logging
import threading
import time
import weakref
from collections.abc import Callable
from datetime import datetime, timedelta
from importlib import import_module
from pathlib import Path
from shutil import rmtree
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pytest_django.fixtures import Settings

from apps.sync import adapters, services
from apps.sync.models import Machine
from apps.sync.services.lock import changing_folder
from apps.sync.services.open_backup import LastOpened
from apps.sync.tests.fakes import FakeKeys, make_unreadable, wait_until
from apps.sync.tests.laptop import NOW, SECRET, close_thread_connections
from shared.privacy import PrivacyMode

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
STAMP = "20261201-160000"  # NOW in Vietnam
LATER = NOW + timedelta(hours=1)
LATER_STAMP = "20261201-170000"
STORY = UUID(int=7)
RECORD = {"entry": {"id": str(STORY), "review": "Nhận xét CANARY-PRIVATE"}, "module": None}
MODULE = import_module("apps.sync.services.open_backup")  # the package names its function so

pytestmark = pytest.mark.django_db


def _nothing() -> None:
    return


class FakeReader:
    """A `BackupReader` that answers for this machine, unless the test gives another answer."""

    def __init__(self) -> None:
        self.answer: object = None
        self.error: Exception | None = None
        self.meanwhile: Callable[[], object] = _nothing
        self.given: list[bytes] = []

    def read(self, data: bytes) -> bytes:
        self.given.append(data)
        self.meanwhile()
        if self.error is not None:
            raise self.error
        answer = _answer() if self.answer is None else self.answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()


def _answer(**changed: object) -> dict[str, object]:
    machine = Machine.objects.get()
    return {
        "machine": [machine.name, str(machine.machine_id)],
        "records": [["vault.entry", str(STORY), RECORD]],
        **changed,
    }


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> FakeReader:
    fake = FakeReader()
    monkeypatch.setattr(adapters, "backup_reader", fake)
    return fake


@pytest.fixture(autouse=True)
def last_opened(monkeypatch: pytest.MonkeyPatch) -> LastOpened:
    """Each test starts with nothing open, and waits for another opening a moment only."""
    fresh = LastOpened(waits_for=timedelta(seconds=0.05))
    monkeypatch.setattr(MODULE, "last_opened", fresh)
    return fresh


@pytest.fixture
def on(keys: FakeKeys, google: Path) -> Path:
    """This machine, "desktop", with one backup."""
    keys.set(SECRET)
    services.turn_on(name="desktop", now=NOW)
    assert services.backup_now(now=NOW) == f"desktop-{STAMP}.bak.age"
    return google


def _file(folder: Path, stamp: str = STAMP) -> Path:
    return folder / "PV-Backup" / f"desktop-{stamp}.bak.age"


def _open(at: str = STAMP, *, now: datetime = NOW) -> services.OpenBackup:
    return services.open_backup(at, mode=PRIVATE, now=now)


# --- the list ----------------------------------------------------------------------------------


def test_this_machines_backups_newest_first_and_one_for_each_minute(on: Path) -> None:
    folder = on / "PV-Backup"
    for name in (
        "desktop-20261220-081532.bak.age",
        "desktop-20261220-081501.bak.age",  # the same minute, older
        "desktop-20261220-081459.bak.age",
        "laptop-20261221-080000.bak.age",
        "notes.txt",
    ):
        (folder / name).write_bytes(b"sealed")
    assert [backup.name for backup in services.own_backups(mode=PRIVATE)] == [
        "desktop-20261220-081532.bak.age",
        "desktop-20261220-081459.bak.age",
        f"desktop-{STAMP}.bak.age",
    ]


def test_a_machine_without_a_backup_has_an_empty_list(on: Path) -> None:
    _file(on).unlink()
    assert services.own_backups(mode=PRIVATE) == []


def test_the_list_says_why_there_is_none(on: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        make_unreadable(patch, on / "PV-Backup")
        with pytest.raises(services.SyncFolderUnreadable):
            services.own_backups(mode=PRIVATE)
    rmtree(on)
    with pytest.raises(services.SyncFolderUnreadable):
        services.own_backups(mode=PRIVATE)
    Machine.objects.all().delete()
    with pytest.raises(services.SyncNotOn):
        services.own_backups(mode=PRIVATE)


# --- opening -----------------------------------------------------------------------------------


def test_the_records_of_a_backup_by_kind_and_id(on: Path, reader: FakeReader) -> None:
    opened = _open()
    assert opened.name == f"desktop-{STAMP}.bak.age"
    assert opened.local_time == datetime(2026, 12, 1, 16)  # local, as in the name
    assert opened.records == {("vault.entry", STORY): RECORD}
    [given] = reader.given
    assert given.startswith(b"SQLite format 3\0")


@pytest.mark.parametrize("mode", [PUBLIC, None])
def test_without_the_pin_nothing_is_looked_at(
    on: Path, reader: FakeReader, monkeypatch: pytest.MonkeyPatch, mode: Any
) -> None:
    _open()  # what is still in memory is not shown either
    reader.given.clear()

    def touched(*args: object) -> None:
        pytest.fail("the folder was looked at")

    for name in ("chosen_base_dir", "sync_base_dir", "backup_folder"):
        monkeypatch.setattr(adapters, name, touched)
    with CaptureQueriesContext(connection) as queries:
        with pytest.raises(services.NeedsPin):
            services.own_backups(mode=mode)
        for at in (STAMP, "20200101-000000"):  # whether it exists or not
            with pytest.raises(services.NeedsPin):
                services.open_backup(at, mode=mode, now=NOW)
    assert (len(queries), reader.given) == (0, [])


NOT_ON = "Máy này chưa bật đồng bộ: bấm “Bật đồng bộ” ở trang Đồng bộ."
FOLDER = "Không đọc được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi thử lại."
CLEARED = "Bản sao lưu này không còn: app chỉ giữ một số bản cũ. Chọn một bản khác."
NOT_OPENED = "Không mở được bản sao lưu: file hỏng hoặc thiếu chìa khóa."
DAMAGED = "Bản sao lưu này bị hỏng. Chọn một bản khác."
ANOTHERS = "Bản sao lưu này không phải của máy này."
NEWER = "Bản sao lưu dùng phiên bản app mới hơn; hãy cập nhật app trước."
OPENING = "Đang mở một bản sao lưu; thử lại sau ít giây."
NOT_READ = "Chưa đọc được bản sao lưu này. Thử lại, hoặc chọn một bản khác."


def _refused(text: str, at: str = STAMP) -> services.BackupError:
    with pytest.raises(services.BackupError) as refused:
        _open(at)
    assert type(refused.value) is not services.BackupError  # a class of its own for each
    assert str(refused.value) == text
    return refused.value


def test_sync_is_not_on(reader: FakeReader) -> None:
    _refused(NOT_ON)
    assert reader.given == []


def test_the_folder_is_gone(on: Path, reader: FakeReader) -> None:
    rmtree(on)
    _refused(FOLDER)


def test_no_folder_is_known(on: Path, reader: FakeReader, settings: Settings) -> None:
    (Path(settings.DATA_DIR) / "sync-folder.txt").unlink()
    _refused(FOLDER)


def test_the_backup_cannot_be_read_now(
    on: Path, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_unreadable(monkeypatch, _file(on))
    _refused(FOLDER)


def test_the_backup_is_there_but_reading_it_fails(
    on: Path, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    def read(self: adapters.SyncFolder, name: str) -> bytes:
        raise PermissionError(f"Drive could not read {name}")

    monkeypatch.setattr(adapters.SyncFolder, "read", read)
    _refused(FOLDER)


@pytest.mark.parametrize("at", [STAMP, "20200101-000000", "x-20261201-160000", "", "..\\..\\x"])
def test_the_backup_is_gone_or_never_was(on: Path, reader: FakeReader, at: str) -> None:
    _file(on).unlink()
    _refused(CLEARED, at)
    assert reader.given == []


def test_a_damaged_file_does_not_open(on: Path, reader: FakeReader) -> None:
    _file(on).write_bytes(b"not sealed")
    _refused(NOT_OPENED)
    _file(on).write_bytes(adapters.seal(b"not gzip", SECRET))
    _refused(NOT_OPENED)
    assert reader.given == []


def test_a_machine_that_lost_its_keys_does_not_open_it(
    on: Path, reader: FakeReader, keys: FakeKeys
) -> None:
    """Sync is on, so it never says to turn it on."""
    keys.stored = None
    for path in on.glob("PV-Chia-khoa*"):
        path.unlink()
    _refused(NOT_OPENED)


def test_looking_puts_no_missing_key_back(on: Path, reader: FakeReader, keys: FakeKeys) -> None:
    """A sync or a backup repairs the key files and the key store; looking changes nothing."""
    [key_file] = on.glob("PV-Chia-khoa*")
    other = "pv1-20261201090500-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
    text = key_file.read_text(encoding="utf-8")
    key_file.unlink()
    (on / "PV-Chia-khoa-khac.txt").write_text(text.replace(SECRET, other), encoding="utf-8")
    before = {path: path.read_bytes() for path in on.rglob("*") if path.is_file()}

    assert _open().records
    _refused(CLEARED, "20200101-000000")

    assert {path: path.read_bytes() for path in on.rglob("*") if path.is_file()} == before
    assert keys.stored == SECRET


def test_the_key_files_cannot_be_read_and_the_key_store_has_no_key(
    on: Path, reader: FakeReader, keys: FakeKeys, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys.stored = None
    [key_file] = on.glob("PV-Chia-khoa*")
    make_unreadable(monkeypatch, key_file)
    _refused(FOLDER)


@pytest.mark.parametrize(("problem", "text"), [("damaged", DAMAGED), ("newer", NEWER)])
def test_a_problem_the_reader_finds(on: Path, reader: FakeReader, problem: str, text: str) -> None:
    reader.answer = {"problem": problem}
    _refused(text)


def test_a_backup_of_another_machine_by_name_or_by_id(on: Path, reader: FakeReader) -> None:
    machine = Machine.objects.get()
    for owner in (["laptop", str(machine.machine_id)], [machine.name, str(uuid4())]):
        reader.answer = _answer(machine=owner)
        _refused(ANOTHERS)


ID = str(STORY)


@pytest.mark.parametrize(
    "wrong",
    [
        b"",
        b"CANARY-PRIVATE is no JSON",
        b"\xff\xfe",
        b"[" * 100_000,
        [],
        {},
        {"problem": "CANARY-PRIVATE"},
        {"machine": None},
        {"machine": ["desktop"]},
        {"records": None},
        {"records": [["vault.entry", ID]]},
        {"records": [["vault.entry", "CANARY-PRIVATE", {}]]},
        {"records": [[None, ID, {}]]},
        {"records": [["vault.entry", ID, "CANARY-PRIVATE"]]},
    ],
)
def test_an_answer_of_the_wrong_shape(on: Path, reader: FakeReader, wrong: Any) -> None:
    is_part = isinstance(wrong, dict) and not wrong.keys().isdisjoint({"machine", "records"})
    reader.answer = _answer(**wrong) if is_part else wrong
    _refused(NOT_READ)


@pytest.mark.parametrize("error", [adapters.BackupNotRead(), RuntimeError("CANARY-PRIVATE")])
def test_a_failure_shows_and_logs_no_value(
    on: Path, reader: FakeReader, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    reader.error = error
    with caplog.at_level(logging.DEBUG):
        refused = _refused(NOT_READ)
    assert type(error).__name__ in caplog.text
    for private in ("CANARY-PRIVATE", STAMP, "desktop", str(on)):
        assert private not in caplog.text
    assert "CANARY-PRIVATE" not in repr(refused)
    assert refused.__suppress_context__


def test_what_was_opened_is_in_no_repr_and_no_log(
    on: Path, reader: FakeReader, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        opened = _open()
    assert "CANARY-PRIVATE" not in repr(opened)
    assert "review" not in repr(opened)
    assert caplog.text == ""


# --- the last opened one stays in memory -------------------------------------------------------


def test_a_second_opening_reads_nothing_until_10_minutes_after_the_last_use(
    on: Path, reader: FakeReader
) -> None:
    first = _open()
    almost = timedelta(minutes=9, seconds=59)
    assert _open(now=NOW + almost) is first
    assert _open(now=NOW + 2 * almost) is first  # counted from the last use
    assert len(reader.given) == 1
    again = _open(now=NOW + 2 * almost + timedelta(minutes=10, seconds=1))
    assert again is not first
    assert again == first
    assert len(reader.given) == 2


def test_a_clock_set_back_reads_again(on: Path, reader: FakeReader) -> None:
    _open()
    _open(now=NOW - timedelta(minutes=1))
    assert len(reader.given) == 2


def test_another_backup_is_read_and_takes_the_place(on: Path, reader: FakeReader) -> None:
    services.backup_now(now=LATER)
    first = _open()
    other = _open(LATER_STAMP)
    assert (first.name, other.name) == (_file(on).name, _file(on, LATER_STAMP).name)
    _open()
    assert len(reader.given) == 3  # only the last one is kept


def test_another_folder_or_machine_is_read_again(
    on: Path, reader: FakeReader, settings: Settings
) -> None:
    _open()
    Machine.objects.update(machine_id=uuid4())
    _open()
    assert len(reader.given) == 2
    settings.SYNC_DIR = on.with_name("moved")
    (settings.SYNC_DIR / "PV-Backup").mkdir(parents=True)
    _file(settings.SYNC_DIR).write_bytes(_file(on).read_bytes())
    _open()
    assert len(reader.given) == 3


def test_a_backup_being_looked_at_survives_its_own_clearing(on: Path, reader: FakeReader) -> None:
    first = _open()
    _file(on).unlink()
    assert _open() is first


def test_a_failure_keeps_what_was_open(on: Path, reader: FakeReader) -> None:
    first = _open()
    _refused(CLEARED, LATER_STAMP)
    assert _open() is first


def test_the_records_leave_the_memory_after_their_last_use(
    on: Path, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without any other request: a timer drops them."""
    kept = 2.0
    monkeypatch.setattr(MODULE, "last_opened", LastOpened(kept_for=timedelta(seconds=kept)))
    opened = weakref.ref(_open())
    time.sleep(kept * 0.6)
    assert opened() is not None
    _open()  # used again: the time starts over
    time.sleep(kept * 0.6)
    assert opened() is not None
    wait_until(lambda: opened() is None)
    assert len(reader.given) == 1
    _open()
    assert len(reader.given) == 2


class TimerThatCannotStart(threading.Timer):
    def start(self) -> None:
        raise RuntimeError("can't start new thread CANARY-PRIVATE")


@pytest.mark.parametrize("is_open", [False, True], ids=["just read", "used again"])
def test_nothing_is_kept_that_no_timer_would_drop(
    on: Path,
    reader: FakeReader,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    is_open: bool,
) -> None:
    if is_open:
        _open()
    with monkeypatch.context() as patch, caplog.at_level(logging.DEBUG):
        patch.setattr(threading, "Timer", TimerThatCannotStart)
        _refused(NOT_READ)
    assert "RuntimeError" in caplog.text
    assert "CANARY-PRIVATE" not in caplog.text
    assert len(reader.given) == 1
    assert _open().records  # free again
    assert len(reader.given) == 2  # read again: it was not in memory any more


class TimerThatCannotBeMade(threading.Timer):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise MemoryError


def test_what_was_open_is_dropped_when_no_timer_can_be_made(
    on: Path, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = weakref.ref(_open())
    with monkeypatch.context() as patch:
        patch.setattr(threading, "Timer", TimerThatCannotBeMade)
        _refused(NOT_READ)
    gc.collect()  # the frames of the error held it too
    assert opened() is None


# --- meanwhile ---------------------------------------------------------------------------------


def test_one_opening_at_a_time(on: Path, reader: FakeReader) -> None:
    services.backup_now(now=LATER)
    seen: list[str] = []

    def another() -> None:
        reader.meanwhile = _nothing
        _refused(OPENING, LATER_STAMP)
        seen.append("refused")

    reader.meanwhile = another
    _open()
    assert seen == ["refused"]
    _open(LATER_STAMP)  # free again


def test_an_opening_that_fails_lets_the_next_one_in(on: Path, reader: FakeReader) -> None:
    reader.error = RuntimeError()
    _refused(NOT_READ)
    reader.error = None
    assert _open().records
    with changing_folder():
        pass


@pytest.mark.django_db(transaction=True)
def test_two_requests_at_once_read_once(
    on: Path, reader: FakeReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(MODULE, "last_opened", LastOpened())
    reading, go_on = threading.Event(), threading.Event()
    found: list[services.OpenBackup] = []
    answer = json.dumps(_answer()).encode()

    def wait() -> None:
        reading.set()
        assert go_on.wait(10)

    def request(now: datetime) -> None:
        try:
            found.append(_open(now=now))
        finally:
            close_thread_connections()

    reader.answer, reader.meanwhile = answer, wait
    first = threading.Thread(target=request, args=(NOW,))
    # Its clock was read a moment before the other's, though it comes second.
    second = threading.Thread(target=request, args=(NOW - timedelta(milliseconds=5),))
    first.start()
    try:
        assert reading.wait(10)
        second.start()
        second.join(0.2)
        assert second.is_alive()  # it waits
    finally:
        go_on.set()
        first.join(10)
        second.join(10)
    assert len(reader.given) == 1
    assert found[0] is found[1]


def test_the_folder_stays_and_the_app_goes_on_but_a_backup_can_be_made(
    on: Path, reader: FakeReader
) -> None:
    made: list[str] = []

    def meanwhile() -> None:
        with pytest.raises(services.SyncBusy), changing_folder():
            pytest.fail("the folder changed under it")
        with pytest.raises(services.SyncBusy):
            services.leave_for(services.ExitCode.OPEN_RESTORE)
        made.append(services.backup_now(now=LATER))

    reader.meanwhile = meanwhile
    _open()
    assert made == [_file(on, LATER_STAMP).name]
    with changing_folder():
        pass  # free again
