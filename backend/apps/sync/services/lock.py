"""Who may use the sync folder now, in this process (docs/modules/sync.md → Turning on from
the page (S5b)). Two rules:

- One sync at a time (timer and button).
- *Using* the folder (a sync, a backup, new pictures: any number at once) and *changing* it
  (turning on, another folder, another name) exclude each other. Otherwise a picture could be
  written to the old folder while its row, saved later, belongs to the new one.

Lock order: one sync → using the folder → one backup (`backup.py`). No deadlock: a change
never waits, it refuses at once, and nobody can be using the folder while one runs. So only
the first user ever waits, for a change that waits for nobody, and a backup inside a sync is
let in at once. Take it outside any transaction: a change writes to the database.

Cross-process races (`manage.py sync_now`) are caught by the `Machine.sequence` and
`OutgoingBundle` check when a push commits."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from apps.sync.services.secrets import SyncError

_syncing = threading.Lock()


class SyncBusy(SyncError):
    public_message = "Đang đồng bộ; thử lại sau ít giây."


class _FolderUse:
    # Pattern: Readers-writer lock whose writer refuses instead of waiting.
    def __init__(self) -> None:
        self._state = threading.Condition()
        self._users = 0
        self._is_changing = False

    @contextmanager
    def using(self) -> Iterator[None]:
        with self._state:
            self._state.wait_for(lambda: not self._is_changing)
            self._users += 1
        try:
            yield
        finally:
            with self._state:
                self._users -= 1

    @contextmanager
    def changing(self) -> Iterator[None]:
        with self._state:
            if self._is_changing or self._users:
                raise SyncBusy
            self._is_changing = True
        try:
            yield
        finally:
            with self._state:
                self._is_changing = False
                self._state.notify_all()


_folder_use = _FolderUse()


@contextmanager
def using_folder() -> Iterator[None]:
    """Hold the folder and the machine's name as they are, from choosing the folder until what
    was written there is recorded. Waits while they are being changed."""
    with _folder_use.using():
        yield


@contextmanager
def changing_folder() -> Iterator[None]:
    """Change the folder or the name, alone; `SyncBusy` at once while anybody uses them."""
    with _folder_use.changing():
        yield


@contextmanager
def sync_lock() -> Iterator[None]:
    """The one sync of this process, using the folder; `SyncBusy` when another one runs."""
    if not _syncing.acquire(blocking=False):
        raise SyncBusy
    try:
        with using_folder():
            yield
    finally:
        _syncing.release()
