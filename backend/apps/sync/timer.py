"""Automatic sync (docs/modules/sync.md → Slice 4): at app start and every 15 minutes
while the app runs, in one background thread of the real app process (started from
`config/wsgi.py` only when `SYNC_AUTOMATIC` is on: real use, never development or
tests). It runs the same `sync_now` as the button; a run that fails is kept as a
problem for admin and the next run tries again, so the thread never dies. After the sync and
the backup check, each registered module does its own part (`hooks`)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from django.db import DatabaseError, close_old_connections

from apps.sync import hooks, services
from apps.vault import services as vault

logger = logging.getLogger("sync.timer")

INTERVAL_SECONDS = 15 * 60


class StopSignal(Protocol):
    def wait(self, timeout: float) -> bool:
        """Wait up to `timeout` seconds; True once the loop must stop."""
        ...


class SyncTimer:
    def __init__(
        self,
        *,
        now: Callable[[], datetime],
        stop: StopSignal,
        run: Callable[..., services.SyncResult] = services.sync_now,
    ) -> None:
        self._now, self._stop, self._run = now, stop, run

    def tick(self) -> None:
        close_old_connections()  # this thread's own database connection, kept fresh
        try:
            self._sync()
            try:
                services.backup_if_due(now=self._now())
            except services.BackupError:
                pass  # the service already kept the problem when there is one
            except Exception as error:
                logger.error("automatic backup failed (%s)", type(error).__name__)
            hooks.run_after_sync()  # last: it may take minutes, and needs neither to succeed
        finally:
            close_old_connections()

    def _sync(self) -> None:
        try:
            self._run(now=self._now())
        except services.MachineBusy:  # no problem to show: the next run takes it up again
            logger.warning("automatic sync put off: the machine is busy")
        except services.SyncError:
            pass  # already kept as a problem, or sync is not set up on this machine
        except Exception as error:  # a bug must not end automatic sync for good
            # The type only: an exception's text could hold a value.
            logger.error("automatic sync failed (%s)", type(error).__name__)
            try:
                services.note_unexpected_failure(now=self._now())
            except DatabaseError:
                logger.error("automatic sync could not keep its problem")  # next run tries

    def loop(self) -> None:
        self.tick()
        while not self._stop.wait(INTERVAL_SECONDS):
            self.tick()


def start() -> threading.Thread:
    """Run the timer in a daemon thread: it ends with the app process."""
    timer = SyncTimer(now=vault.clock.now, stop=threading.Event())
    thread = threading.Thread(target=timer.loop, name="pv-sync", daemon=True)
    thread.start()
    return thread
