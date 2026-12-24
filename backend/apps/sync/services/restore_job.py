"""The one restore of the restore page, in a thread of its own that waits for the owner's answers
(docs/modules/sync.md → Restore from the app (S8)). The page's own threads only read the state and
answer; none of them touches the database through Django."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import uuid4

from apps.sync import adapters
from apps.sync.services.backup import (
    BackupError,
    MissingOwnBundles,
    RestoreChoice,
    restore_backup,
    restore_backup_giving_up,
)
from apps.sync.services.folder import SetupError, accepted_folder
from apps.sync.services.leave import ExitCode, leave_for
from apps.sync.services.lock import SyncBusy
from shared.sync_folder import same_folder

logger = logging.getLogger("sync.restore")

# Less than the hour after which a clean-up takes the temporary copies.
ANSWER_SECONDS = 30 * 60
_UNEXPECTED_MESSAGE = (
    "Có lỗi không lường trước nên chưa khôi phục được. Thử lại; nếu vẫn lỗi, đóng cửa sổ "
    "Personal Vault rồi mở lại."
)


class JobState(StrEnum):
    CHOOSING = "choosing"  # no restore yet, or the owner said "no"
    PREPARING = "preparing"
    ASKING = "asking"
    INSTALLING = "installing"
    DONE = "done"
    FAILED = "failed"  # nothing was replaced; another try may start
    LEAVING = "leaving"  # this server is ending


@dataclass(frozen=True)
class Job:
    """What the page shows."""

    state: JobState
    id: str = ""
    backup: str = ""  # the file name
    folder: str | None = None  # named by the owner, and not kept yet
    choice: RestoreChoice | None = None
    message: str = ""
    missing: tuple[str, ...] = ()  # own bundles that the owner may give up


class _Restore(Protocol):
    def __call__(
        self,
        name: str,
        *,
        now: datetime,
        confirm: Callable[[RestoreChoice], bool] | None = None,
        folder: str | None = None,
    ) -> bool: ...


class RestoreJob:
    # Pattern: State — `_job` is replaced whole, and each method acts from its own states only.
    # Every method that changes something says whether it did.
    def __init__(
        self,
        *,
        restore: _Restore = restore_backup,
        restore_giving_up: _Restore = restore_backup_giving_up,
        answer_seconds: float = ANSWER_SECONDS,
    ) -> None:
        self._restore, self._restore_giving_up = restore, restore_giving_up
        self._answer_seconds = answer_seconds
        self._changed = threading.Condition()
        self._job = Job(JobState.CHOOSING)
        self._answer: bool | None = None
        self._worker: threading.Thread | None = None

    def current(self) -> Job:
        with self._changed:
            return self._job

    def start(self, name: str, *, now: datetime, folder: str | None = None) -> bool:
        with self._changed:
            return self._begin(self._restore, name, now=now, folder=folder)

    def start_giving_up(self, job_id: str, *, now: datetime) -> bool:
        """Try the failed job `job_id` again without its missing bundles."""
        with self._changed:
            failed = self._job
            if failed.id != job_id or not failed.missing:
                return False
            return self._begin(
                self._restore_giving_up, failed.backup, now=now, folder=failed.folder
            )

    def _begin(self, restore: _Restore, name: str, *, now: datetime, folder: str | None) -> bool:
        if self._job.state not in (JobState.CHOOSING, JobState.FAILED):
            return False
        job = Job(JobState.PREPARING, id=uuid4().hex, backup=name, folder=folder)
        worker = threading.Thread(
            target=self._run, args=(job, restore, now), name="pv-restore", daemon=True
        )
        worker.start()  # it changes the state only once this call has let go of it
        self._job, self._answer, self._worker = job, None, worker
        return True

    def agree(self, job_id: str) -> bool:
        with self._changed:
            if not self._is_waiting_for(job_id):
                return False
            self._answer = True
            self._job = replace(self._job, state=JobState.INSTALLING)
            self._changed.notify_all()
            return True

    def decline(self, job_id: str) -> bool:
        """Say "no", and come back when the temporary copy is gone."""
        with self._changed:
            if not self._is_waiting_for(job_id):
                return False
            self._refuse()
            worker = self._worker
        _wait_for(worker)
        return True

    def leave(self) -> bool:
        """End this server so that the app opens: refused while the data is being worked on, a
        "no" first while it asks. `SyncBusy` when the folder is in use."""
        with self._changed:
            before = self._job
            if before.state in (JobState.PREPARING, JobState.INSTALLING):
                return False
            if before.state is JobState.LEAVING:
                return True
            if before.state is JobState.ASKING:
                self._refuse()
            self._job = Job(JobState.LEAVING)
            worker = self._worker
        _wait_for(worker)
        try:
            leave_for(ExitCode.OPEN_APP)
        except SyncBusy:
            is_done = before.state is JobState.DONE
            with self._changed:
                self._job = before if is_done else Job(JobState.CHOOSING)
            raise
        return True

    def _is_waiting_for(self, job_id: str) -> bool:
        is_asked = self._job.state is JobState.ASKING and self._answer is None
        return is_asked and self._job.id == job_id

    def _refuse(self) -> None:
        self._answer = False
        self._changed.notify_all()

    # --- the worker thread ---------------------------------------------------------------

    def _run(self, job: Job, restore: _Restore, now: datetime) -> None:
        end = self._outcome(job, restore, now=now)
        with self._changed:
            if self._job.state is not JobState.LEAVING:
                self._job = end

    def _outcome(self, job: Job, restore: _Restore, *, now: datetime) -> Job:
        missing: tuple[str, ...] = ()
        try:
            folder = _unless_kept(job.folder)
            is_restored = restore(job.backup, now=now, confirm=self._ask, folder=folder)
            return Job(JobState.DONE if is_restored else JobState.CHOOSING)
        except MissingOwnBundles as error:
            message, missing = str(error), error.numbers
        except BackupError as error:
            message = str(error)
        except BaseException as error:
            # Also a `SystemExit`, which a command run by the restore may raise: it would end
            # this thread without a word, and the page would wait for ever.
            # The original message may hold local paths or private data.
            logger.error("a restore failed (%s)", type(error).__name__)
            message = _UNEXPECTED_MESSAGE
        return replace(
            job,
            state=JobState.FAILED,
            folder=_unless_kept(job.folder),
            message=message,
            missing=missing,
        )

    def _ask(self, choice: RestoreChoice) -> bool:
        with self._changed:
            self._job = replace(self._job, state=JobState.ASKING, choice=choice)
            self._changed.wait_for(lambda: self._answer is not None, timeout=self._answer_seconds)
            if self._answer is None:
                self._answer = False  # an answer that comes now is too late
            return self._answer


def _wait_for(worker: threading.Thread | None) -> None:
    if worker is not None:
        worker.join()


def _unless_kept(folder: str | None) -> str | None:
    """`folder`, or None once a restore has kept it as this computer's own: naming a folder is
    refused as soon as the kept one can be used, also for a second try."""
    if folder is None:
        return None
    try:
        kept = adapters.chosen_base_dir()
        return None if kept is not None and same_folder(accepted_folder(folder), kept) else folder
    except OSError, SetupError:
        return folder  # the restore itself says what is wrong with it


# The one job of the restore server (`config/wsgi_restore.py`).
current_restore = RestoreJob()
