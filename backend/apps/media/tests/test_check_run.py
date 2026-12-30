"""The long work of "Kiểm tra ảnh": one worker at a time, and what each mode is told of it
(docs/modules/small-gaps.md → 4. Pictures)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from sqlite3 import Connection
from threading import Event, current_thread
from threading import enumerate as running_threads
from typing import Any

import pytest
from django.db import transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.signals import connection_created

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, services
from apps.media.models import Media
from apps.media.selectors import LOW_DISK_NOTE
from apps.media.services import check, check_run
from apps.media.services.check import Step
from apps.media.services.check_run import (
    CHECKED_MESSAGE,
    FINE_MESSAGE,
    STOPPED_MESSAGE,
    RunState,
)
from apps.media.tests.factories import T0, picture_bytes, upload
from apps.sync import services as sync
from apps.sync.models import Machine
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from shared.sync_folder import write_sync_folder
from tests.helpers import FakeClock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
WORKER = "pv-media-check"
RUNNING_TEXT = "Đang kiểm tra rồi. Chờ xong rồi bấm lại."


@pytest.fixture(autouse=True)
def _two_days_later(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(T0 + timedelta(days=2)))


@pytest.fixture
def here(drive: Path, settings: Any) -> Path:
    return Path(settings.DATA_DIR) / "media"


def _add(name: str = "Synthetic story", *, color: str = "red", nsfw: bool = False) -> Media:
    [row] = services.add_media(
        make_fiction(name, nsfw=nsfw).pk,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color=color))],
        now=T0,
    )
    return row


def _hidden(color: str = "blue") -> Media:
    return _add("Synthetic CANARY-PRIVATE story", color=color, nsfw=True)


def _lose_folder(settings: Any) -> None:
    settings.SYNC_DIR = None
    write_sync_folder(Path(settings.DATA_DIR), Path(settings.DATA_DIR).parent / "gone")


# --- the real worker ----------------------------------------------------------------------------


def _join() -> None:
    for thread in running_threads():
        if thread.name == WORKER:
            thread.join(timeout=15)
            assert not thread.is_alive()


@pytest.fixture
def join_worker() -> Iterator[Callable[[], None]]:
    """Wait for the worker, and close its database handles: Django keeps those of the shared
    in-memory database of the tests open."""
    handles: list[Connection] = []

    def capture(connection: BaseDatabaseWrapper, **kwargs: object) -> None:
        if current_thread().name == WORKER and isinstance(connection.connection, Connection):
            handles.append(connection.connection)

    connection_created.connect(capture)
    try:
        yield _join
    finally:
        _join()
        connection_created.disconnect(capture)
        for handle in handles:
            handle.close()


@pytest.mark.django_db(transaction=True)
def test_the_worker_mends_after_the_request_and_ends(
    drive: Path, here: Path, join_worker: Callable[[], None]
) -> None:
    row = _add()
    (drive / services.original_path(row)).unlink()
    with transaction.atomic():
        services.start_repair(mode=PRIVATE)
        assert services.check_progress(mode=PRIVATE).state is RunState.IDLE  # not before
    join_worker()
    assert (drive / services.original_path(row)).is_file()
    done = services.check_progress(mode=PRIVATE)
    assert (done.state, done.message) == (RunState.DONE, "Đã sửa 1 ảnh.")
    services.start_check()
    join_worker()
    assert services.check_progress(mode=PRIVATE).state is RunState.DONE


@pytest.mark.django_db(transaction=True)
def test_a_request_that_is_rolled_back_starts_nothing(drive: Path) -> None:
    with transaction.atomic():
        services.start_check()
        transaction.set_rollback(True)
    assert services.check_progress(mode=PRIVATE).state is RunState.IDLE
    assert not [thread for thread in running_threads() if thread.name == WORKER]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["check", "repair"])
def test_a_second_start_is_refused_while_one_runs(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch,
    join_worker: Callable[[], None], first: str,
) -> None:  # fmt: skip
    row = _add()
    (drive / services.original_path(row)).write_bytes(b"synthetic damage")
    entered, release = Event(), Event()

    class Slow(adapters.LocalPictures):
        def read(self, rel: str) -> bytes:
            if current_thread().name == WORKER:
                entered.set()
                assert release.wait(10)
            return super().read(rel)

    monkeypatch.setattr(adapters, "local_pictures", lambda: Slow(here))
    starts: tuple[Callable[[], None], ...] = (
        services.start_check,
        lambda: services.start_repair(mode=PRIVATE),
    )
    try:
        starts[0 if first == "check" else 1]()
        assert entered.wait(10)
        for start in starts:
            with pytest.raises(errors.CheckRunning) as refused:
                start()
            assert refused.value.public_message == RUNNING_TEXT
        running = services.check_progress(mode=PRIVATE).state
        assert running is (RunState.CHECKING if first == "check" else RunState.REPAIRING)
    finally:
        release.set()
    join_worker()
    assert services.check_progress(mode=PRIVATE).state is RunState.DONE
    services.start_check()  # and then one may start again
    join_worker()


@pytest.mark.django_db
def test_two_starts_in_the_same_moment_make_one_worker(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both asked before either began: the second is refused when it would begin."""
    begun: list[object] = []
    monkeypatch.setattr(check_run, "_spawn", lambda run, steps: begun.append(run))
    check_run._begin(RunState.CHECKING, iter(()))
    with pytest.raises(errors.CheckRunning):
        check_run._begin(RunState.REPAIRING, iter(()))
    assert len(begun) == 1


@pytest.mark.django_db
def test_a_worker_that_cannot_start_blocks_no_later_one(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(run: object, steps: object) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(check_run, "_spawn", refuse)
    with pytest.raises(RuntimeError):
        check_run._begin(RunState.CHECKING, iter(()))
    assert services.check_progress(mode=PRIVATE).state is RunState.IDLE


# --- how it ends --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_what_was_mended_and_what_was_not_is_told(drive: Path, here: Path, inline: Any) -> None:
    mended = [_add(color=color) for color in ("red", "blue")]
    lost = _add(color="green")
    for row in (*mended, lost):
        (drive / services.original_path(row)).unlink()
    (here / services.original_path(lost)).unlink()
    with inline():
        services.start_repair(mode=PRIVATE)
    told = services.check_progress(mode=PRIVATE)
    assert told.message == "Đã sửa 2 ảnh. 1 ảnh chưa sửa được."
    with inline():
        services.start_repair(mode=PRIVATE)
    assert services.check_progress(mode=PRIVATE).message == "1 ảnh chưa sửa được."


@pytest.mark.django_db
def test_a_picture_with_one_file_left_over_is_not_counted_as_mended(
    drive: Path, here: Path, inline: Any
) -> None:
    row = _add()
    (drive / services.original_path(row)).unlink()
    for root in (drive, here):
        (root / services.small_path(row)).unlink()
    with inline():
        services.start_repair(mode=PRIVATE)
    assert services.check_progress(mode=PRIVATE).message == "1 ảnh chưa sửa được."


@pytest.mark.django_db
def test_no_room_says_what_the_sync_page_says(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, inline: Any
) -> None:
    row = _add()
    (here / services.original_path(row)).unlink()
    monkeypatch.setattr(adapters, "free_bytes", lambda path: 0)
    with inline():
        services.start_repair(mode=PRIVATE)
    assert LOW_DISK_NOTE == (
        "Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải: dọn bớt ổ đĩa, app sẽ tự tải tiếp."
    )
    told = services.check_progress(mode=PRIVATE)
    assert told.message == f"1 ảnh chưa sửa được. {LOW_DISK_NOTE}"


@pytest.mark.django_db
def test_an_unexpected_error_ends_the_work_and_says_so(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, inline: Any,
) -> None:  # fmt: skip
    first, second = _add(), _add(color="blue")
    for row in (first, second):
        (drive / services.original_path(row)).unlink()
    written: list[str] = []

    class Breaking(adapters.MediaFolder):
        def write_new(self, rel: str, data: bytes) -> None:
            if written:
                raise RuntimeError("synthetic CANARY-PRIVATE failure")
            written.append(rel)
            super().write_new(rel, data)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapters, "media_folder", lambda: Breaking(drive))
        with inline():
            services.start_repair(mode=PRIVATE)
    told = services.check_progress(mode=PRIVATE)
    assert told.state is RunState.STOPPED
    assert STOPPED_MESSAGE == "Việc kiểm tra dừng giữa chừng. Bấm lại để làm tiếp."
    assert told.message == f"Đã sửa 1 ảnh. {STOPPED_MESSAGE}"
    assert "RuntimeError" in caplog.text
    assert "CANARY" not in caplog.text
    with inline():
        services.start_repair(mode=PRIVATE)
    assert services.check_progress(mode=PRIVATE).message == "Đã sửa 1 ảnh."
    assert services.quick_look(mode=PRIVATE).lines == ()


@pytest.mark.django_db
def test_the_worker_stopped_at_each_step_leaves_whole_files(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, inline: Any
) -> None:
    row = _add()
    rel = services.original_path(row)
    good = (drive / rel).read_bytes()

    def broken(*args: object, **kwargs: object) -> Any:
        raise RuntimeError("synthetic")

    for where, name in (
        (adapters.LocalPictures, "has"),
        (adapters.LocalPictures, "read"),
        (adapters.MediaFolder, "has"),
        (adapters.MediaFolder, "read"),
        (adapters.MediaFolder, "replace"),
    ):
        (drive / rel).write_bytes(b"synthetic damage")
        check._verdicts.clear()
        services.quick_look(mode=PRIVATE)  # so that only the worker meets the error
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(where, name, broken)
            with inline():
                services.start_repair(mode=PRIVATE)
        assert services.check_progress(mode=PRIVATE).message == STOPPED_MESSAGE, name
        assert (drive / rel).read_bytes() == b"synthetic damage"
        assert (here / rel).read_bytes() == good
        with sync.using_folder():
            pass  # let go of
    with inline():
        services.start_repair(mode=PRIVATE)
    assert (drive / rel).read_bytes() == good


@pytest.mark.django_db
def test_the_folder_gone_during_the_work_gives_its_own_message(
    drive: Path, settings: Any, monkeypatch: pytest.MonkeyPatch, inline: Any
) -> None:
    (drive / services.original_path(_add())).unlink()
    with inline():
        services.start_repair(mode=PRIVATE)
        _lose_folder(settings)  # after the start was accepted
    told = services.check_progress(mode=PRIVATE)
    assert told.state is RunState.STOPPED
    assert told.message == sync.SyncFolderFailed.public_message


@pytest.mark.django_db
def test_a_start_without_sync_or_folder_is_refused_with_its_message(
    drive: Path, settings: Any, inline: Any
) -> None:
    with inline():
        settings.SYNC_DIR = None
        with pytest.raises(sync.NoSyncFolder):
            services.start_repair(mode=PRIVATE)
        _lose_folder(settings)
        with pytest.raises(sync.SyncFolderFailed):
            services.start_repair(mode=PRIVATE)
        services.start_check()  # this machine's files need no folder
    assert services.check_progress(mode=PRIVATE).state is RunState.DONE
    Machine.objects.all().delete()
    for start in (services.start_check, lambda: services.start_repair(mode=PRIVATE)):
        with pytest.raises(sync.NotSetUp):
            start()


# --- what each mode is told -----------------------------------------------------------------------


@pytest.mark.django_db
def test_progress_has_numbers_only_with_the_pin(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add()
    _hidden()
    seen: list[tuple[int | None, int | None, int | None, int | None]] = []

    def watch(steps: Iterator[Step]) -> Iterator[Step]:
        for step in steps:
            yield step
            private = services.check_progress(mode=PRIVATE)
            public = services.check_progress(mode=PUBLIC)
            assert private.state is public.state is RunState.CHECKING
            assert private.message == public.message == ""
            seen.append((private.checked, private.total, public.checked, public.total))

    monkeypatch.setattr(check_run, "_spawn", lambda run, steps: check_run.work(run, watch(steps)))
    check_run._begin(RunState.CHECKING, check.check_all())
    assert seen == [(1, 2, None, None), (2, 2, None, None)]


@pytest.mark.django_db
def test_the_result_of_a_repair_with_the_pin_says_nothing_of_nsfw_without_it(
    drive: Path, inline: Any
) -> None:
    hidden = _hidden()
    (drive / services.original_path(hidden)).unlink()
    with inline():
        services.start_repair(mode=PRIVATE)
    assert services.check_progress(mode=PRIVATE).message == "Đã sửa 1 ảnh."
    assert services.check_progress(mode=PRIVATE, only_nsfw=True).message == "Đã sửa 1 ảnh."
    assert services.check_progress(mode=PUBLIC).message == CHECKED_MESSAGE

    normal, other = _add(), _hidden("green")
    for row in (normal, other):
        (drive / services.original_path(row)).unlink()
    with inline():
        services.start_repair(mode=PRIVATE)
    assert services.check_progress(mode=PRIVATE).message == "Đã sửa 2 ảnh."
    assert services.check_progress(mode=PUBLIC).message == "Đã sửa 1 ảnh."
    assert services.check_progress(mode=PRIVATE, only_nsfw=True).message == "Đã sửa 1 ảnh."


@pytest.mark.django_db
def test_no_room_for_an_nsfw_picture_is_not_told_without_the_pin(
    drive: Path, here: Path, monkeypatch: pytest.MonkeyPatch, inline: Any
) -> None:
    (here / services.original_path(_hidden())).unlink()
    monkeypatch.setattr(adapters, "free_bytes", lambda path: 0)
    with inline():
        services.start_repair(mode=PRIVATE)
    assert LOW_DISK_NOTE in services.check_progress(mode=PRIVATE).message
    assert services.check_progress(mode=PUBLIC).message == CHECKED_MESSAGE


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "told"),
    # Mended before the hidden one, by its name, or after it: then not before the error.
    [("Synthetic a", "Đã sửa 1 ảnh."), ("Synthetic z", CHECKED_MESSAGE)],
)
def test_a_repair_with_the_pin_that_stops_tells_the_normal_pictures_only(
    drive: Path, inline: Any, name: str, told: str
) -> None:
    for row in (_add(name), _hidden()):
        (drive / services.original_path(row)).unlink()

    class Breaking(adapters.MediaFolder):
        def write_new(self, rel: str, data: bytes) -> None:
            super().write_new(rel, data)
            if len(list(drive.rglob("*.age"))) == 4:
                raise RuntimeError("synthetic")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapters, "media_folder", lambda: Breaking(drive))
        with inline():
            services.start_repair(mode=PRIVATE)
    private = services.check_progress(mode=PRIVATE)
    public = services.check_progress(mode=PUBLIC)
    assert private.state is RunState.STOPPED
    assert private.message == f"Đã sửa 1 ảnh. {STOPPED_MESSAGE}"
    assert (public.state, public.message) == (RunState.DONE, told)


@pytest.mark.django_db
def test_a_repair_that_finds_all_of_them_fine_says_so(drive: Path, here: Path, inline: Any) -> None:
    normal, hidden = _add(), _hidden()
    locked = {services.original_path(row) for row in (normal, hidden)}

    class Locked(adapters.LocalPictures):
        def read(self, rel: str) -> bytes:
            if rel in locked:
                raise PermissionError("synthetic lock")
            return super().read(rel)

    def lock_for_a_moment() -> None:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(adapters, "local_pictures", lambda: Locked(here))
            with inline():
                services.start_check()

    lock_for_a_moment()
    with inline():
        services.start_repair(mode=PRIVATE)
    for mode in (PRIVATE, PUBLIC):
        told = services.check_progress(mode=mode)
        assert (told.state, told.message) == (RunState.DONE, FINE_MESSAGE)
    assert services.quick_look(mode=PRIVATE).lines == ()

    lock_for_a_moment()  # one is fine and the other is mended: only that is news
    (drive / services.original_path(normal)).write_bytes(b"synthetic damage")
    with inline():
        services.start_repair(mode=PRIVATE)
    assert services.check_progress(mode=PRIVATE).message == "Đã sửa 1 ảnh."
    assert services.check_progress(mode=PRIVATE, only_nsfw=True).message == FINE_MESSAGE
    with inline():
        services.start_repair(mode=PRIVATE)  # nothing to look at: nothing is called fine
    assert services.check_progress(mode=PRIVATE).message == ""


@pytest.mark.django_db
def test_a_thorough_check_without_the_pin_covers_all_and_shows_its_part(
    drive: Path, here: Path, inline: Any, caplog: pytest.LogCaptureFixture
) -> None:
    normal, hidden = _add(), _hidden()
    for row in (normal, hidden):
        path = here / services.original_path(row)
        path.write_bytes(bytes(path.stat().st_size))
    with caplog.at_level(logging.DEBUG), inline():
        services.start_check()
    public = services.quick_look(mode=PUBLIC)
    assert [line.row.pk for line in public.lines] == [normal.pk]
    assert public.pictures == 1
    private = services.quick_look(mode=PRIVATE)  # found by the same check
    assert {line.row.pk for line in private.lines} == {normal.pk, hidden.pk}
    assert "CANARY" not in caplog.text
