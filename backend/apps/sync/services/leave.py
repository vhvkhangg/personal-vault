"""Ending this server so that `scripts/start.cmd` runs the other one, the app or the restore page,
on the same address (docs/modules/sync.md → Restore from the app (S8))."""

from __future__ import annotations

import threading
from contextlib import ExitStack
from enum import IntEnum

from apps.sync import adapters
from apps.sync.services.lock import changing_folder


class ExitCode(IntEnum):
    """What `scripts/start.cmd` does next; 0 and 1 keep their usual meaning."""

    OPEN_RESTORE = 10
    OPEN_APP = 11
    ALREADY_RUNNING = 12


# A waiting page asks for the next server's address until it gets a 200: the app has no restore
# address, and the restore server answers the app's with 404 while it is ending.
RESTORE_ADDRESS = "/khoi-phuc/"
APP_ADDRESS = "/admin/login/"

# Longer than the 2 s after which the restore page loads itself again: every open tab must get the
# waiting page before this server is gone, or it stays on the browser's own error page.
_ANSWER_SECONDS = 3.0

_guard = threading.Lock()
_is_leaving = threading.Event()


def leave_for(code: ExitCode) -> None:
    """End this process soon, with nobody using the sync folder; `SyncBusy` at once when
    somebody does. A second call while the first is at work changes nothing (a double click)."""
    with _guard:
        if _is_leaving.is_set():
            return
        folder = ExitStack()
        folder.enter_context(changing_folder())
        _is_leaving.set()
        # The adapter is read here: a test may have put the real one back when the thread runs.
        threading.Thread(
            target=_end, args=(folder, adapters.process_end, code), name="pv-leave", daemon=True
        ).start()


def _end(folder: ExitStack, process_end: adapters.ProcessEnd, code: ExitCode) -> None:
    with folder:  # to the very end: no sync, backup or picture may begin and be cut off
        try:
            process_end.end(code, after=_ANSWER_SECONDS)
        finally:
            _is_leaving.clear()
