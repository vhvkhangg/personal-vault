"""The one restore of the restore page: its states and who may change them (docs/modules/sync.md →
Restore from the app (S8)). Real restores through the page are in `test_restore_page.py`."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

import pytest
from pytest_django.fixtures import Settings

from apps.sync import adapters, services
from apps.sync.services.lock import using_folder
from apps.sync.services.restore_job import ANSWER_SECONDS, JobState, RestoreJob
from apps.sync.tests.fakes import FakeProcessEnd, wait_until
from apps.sync.tests.laptop import NOW
from shared.sync_folder import write_sync_folder

NAME = "desktop-20261201-160000.bak.age"
CHOICE = services.RestoreChoice(
    backup=services.BackupFile(NAME, "desktop", datetime(2026, 12, 1, 16), 1000),
    given_up=range(0),
    takes_over=False,
    sets_aside=True,
    is_machine_known=True,
    is_waiting_lost=False,
    left_behind=services.LeftBehind.NONE,
)
MISSING = services.MissingOwnBundles(("000002",), is_waiting_missing=False)


class FakeRestore:
    """Stands for `restore_backup`: it stops before it asks, and before it installs."""

    def __init__(self, *errors: BaseException) -> None:
        self.errors = list(errors)
        self.prepared, self.installed = threading.Event(), threading.Event()
        self.calls: list[tuple[str, str | None]] = []
        self.answers: list[bool] = []

    def __call__(
        self,
        name: str,
        *,
        now: datetime,
        confirm: Callable[[services.RestoreChoice], bool] | None = None,
        folder: str | None = None,
    ) -> bool:
        self.calls.append((name, folder))
        assert self.prepared.wait(10)
        if self.errors:
            raise self.errors.pop(0)
        assert confirm is not None
        self.answers.append(confirm(CHOICE))
        if self.answers[-1]:
            assert self.installed.wait(10)
        return self.answers[-1]

    def let_go(self) -> None:
        self.prepared.set()
        self.installed.set()


@pytest.fixture
def restore() -> Iterator[FakeRestore]:
    fake = FakeRestore()
    yield fake
    fake.let_go()


@pytest.fixture
def job(restore: FakeRestore) -> Iterator[RestoreJob]:
    made = RestoreJob(restore=restore)
    yield made
    restore.let_go()
    made.decline(made.current().id)


def _reach(job: RestoreJob, state: JobState) -> str:
    """Wait for `state`; the id of the job then."""
    wait_until(lambda: job.current().state is state)
    return job.current().id


def _ask(job: RestoreJob, restore: FakeRestore) -> str:
    assert job.start(NAME, now=NOW)
    restore.prepared.set()
    return _reach(job, JobState.ASKING)


def test_yes_goes_through_every_state_and_nothing_else_starts_meanwhile(
    job: RestoreJob, restore: FakeRestore
) -> None:
    assert job.current().state is JobState.CHOOSING

    assert job.start(NAME, now=NOW)
    assert job.current().state is JobState.PREPARING
    assert not job.start("another", now=NOW)

    restore.prepared.set()
    asked = _reach(job, JobState.ASKING)
    assert job.current().choice == CHOICE
    assert not job.start("another", now=NOW)

    assert job.agree(asked)
    assert job.current().state is JobState.INSTALLING  # at once: the page is shown next
    assert not job.start("another", now=NOW)

    restore.installed.set()
    _reach(job, JobState.DONE)
    assert not job.start("another", now=NOW)
    assert restore.calls == [(NAME, None)]


def test_no_goes_back_to_choosing_and_the_next_job_has_another_id(
    job: RestoreJob, restore: FakeRestore
) -> None:
    first = _ask(job, restore)
    assert job.decline(first)
    assert job.current().state is JobState.CHOOSING  # the worker has ended
    assert restore.answers == [False]
    assert _ask(job, restore) != first


def test_an_answer_for_another_job_or_state_changes_nothing(
    job: RestoreJob, restore: FakeRestore
) -> None:
    assert not job.agree("")  # nothing was asked yet
    old = _ask(job, restore)
    job.decline(old)
    restore.prepared.clear()
    assert job.start(NAME, now=NOW)
    now_preparing = job.current().id
    assert not job.agree(now_preparing)  # too early
    restore.prepared.set()
    _reach(job, JobState.ASKING)

    for answer in (job.agree, job.decline):
        assert not answer(old)
    assert job.current().state is JobState.ASKING

    assert job.agree(now_preparing)
    assert not job.decline(now_preparing)  # too late
    assert job.current().state is JobState.INSTALLING


def test_no_answer_in_time_counts_as_no(restore: FakeRestore) -> None:
    job = RestoreJob(restore=restore, answer_seconds=0.05)
    restore.prepared.set()
    assert job.start(NAME, now=NOW)
    late = job.current().id
    wait_until(lambda: job.current().state is JobState.CHOOSING)
    assert restore.answers == [False]
    assert not job.agree(late)
    assert job.current().state is JobState.CHOOSING


def test_no_clean_up_takes_the_copy_while_the_owner_may_still_answer(
    tmp_path: Path, settings: Settings
) -> None:
    settings.DATA_DIR = tmp_path
    asked, left = tmp_path / "pv-restore-asked", tmp_path / "pv-restore-left"
    for folder, seconds in ((asked, ANSWER_SECONDS), (left, 2 * ANSWER_SECONDS)):
        folder.mkdir()
        made = NOW.timestamp() - seconds
        os.utime(folder, (made, made))
    adapters.clear_backup_staging(now=NOW)
    assert asked.exists()
    assert not left.exists()


def test_leaving_is_refused_while_the_data_is_worked_on(
    job: RestoreJob, restore: FakeRestore, process_end: FakeProcessEnd
) -> None:
    assert job.start(NAME, now=NOW)
    assert not job.leave()
    assert job.current().state is JobState.PREPARING
    restore.prepared.set()
    job.agree(_reach(job, JobState.ASKING))
    assert not job.leave()
    assert job.current().state is JobState.INSTALLING
    assert process_end.codes == []


def test_leaving_while_it_asks_first_says_no_and_waits_for_the_worker(
    job: RestoreJob, restore: FakeRestore, process_end: FakeProcessEnd
) -> None:
    asked = _ask(job, restore)
    assert job.leave()
    assert restore.answers == [False]  # already: the worker ended first
    assert process_end.ended.wait(10)
    assert process_end.codes == [11]
    assert job.current().state is JobState.LEAVING
    assert not job.agree(asked)
    assert not job.start(NAME, now=NOW)


@pytest.mark.parametrize("end", ["never started", "done"])
def test_leaving_opens_the_app(
    job: RestoreJob, restore: FakeRestore, process_end: FakeProcessEnd, end: str
) -> None:
    if end == "done":
        job.agree(_ask(job, restore))
        restore.installed.set()
        _reach(job, JobState.DONE)
    assert job.leave()
    assert job.leave()  # a second tab
    assert process_end.ended.wait(10)
    assert process_end.codes == [11]


def test_leaving_refused_because_the_folder_is_used_leaves_the_page_working(
    job: RestoreJob, restore: FakeRestore, process_end: FakeProcessEnd
) -> None:
    with using_folder(), pytest.raises(services.SyncBusy):
        job.leave()
    assert process_end.codes == []
    _ask(job, restore)


@pytest.mark.parametrize("error", [RuntimeError, SystemExit])  # a command may raise the second
def test_an_unexpected_error_is_a_fixed_text_and_logged_by_its_type_only(
    caplog: pytest.LogCaptureFixture, error: type[BaseException]
) -> None:
    restore = FakeRestore(error("Truyện CANARY-PRIVATE"))
    restore.let_go()
    job = RestoreJob(restore=restore)
    with caplog.at_level(logging.DEBUG):
        assert job.start(NAME, now=NOW)
        _reach(job, JobState.FAILED)
    assert job.current().message == (
        "Có lỗi không lường trước nên chưa khôi phục được. Thử lại; nếu vẫn lỗi, đóng cửa sổ "
        "Personal Vault rồi mở lại."
    )
    assert error.__name__ in caplog.text
    assert "CANARY-PRIVATE" not in caplog.text
    _ask(job, restore)  # and the page starts again
    job.decline(job.current().id)


def test_a_refusal_shows_its_own_message(restore: FakeRestore, job: RestoreJob) -> None:
    refusal = services.BackupNotListed()
    restore.errors.append(refusal)
    restore.prepared.set()
    assert job.start(NAME, now=NOW, folder="E:\\Drive")
    _reach(job, JobState.FAILED)
    failed = job.current()
    assert (failed.message, failed.missing) == (str(refusal), ())
    assert failed.folder == "E:\\Drive"  # not kept yet, so the page still looks there
    assert not job.start_giving_up(failed.id, now=NOW)  # nothing to give up


def test_missing_own_bundles_can_be_given_up_for_that_very_job(
    tmp_path: Path, settings: Settings
) -> None:
    settings.DATA_DIR, settings.SYNC_DIR = tmp_path, None
    folder = tmp_path.parent / "drive"
    write_sync_folder(tmp_path, folder)  # as the first try did
    restore, giving_up = FakeRestore(MISSING, MISSING), FakeRestore()
    restore.let_go()
    giving_up.let_go()
    job = RestoreJob(restore=restore, restore_giving_up=giving_up)

    assert job.start(NAME, now=NOW, folder=str(folder))
    old = _reach(job, JobState.FAILED)
    assert job.current().missing == ("000002",)
    assert job.start(NAME, now=NOW, folder=str(folder))
    wait_until(lambda: job.current().state is JobState.FAILED and job.current().id != old)
    assert not job.start_giving_up(old, now=NOW)

    assert job.start_giving_up(job.current().id, now=NOW)
    job.agree(_reach(job, JobState.ASKING))
    _reach(job, JobState.DONE)
    # A known machine refuses to be told the folder that it already keeps.
    assert restore.calls == [(NAME, None)] * 2
    assert giving_up.calls == [(NAME, None)]
