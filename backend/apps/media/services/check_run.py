"""The long work of "Kiểm tra ảnh": "Kiểm tra kỹ" and "Sửa" run in the background, one at a time,
and what they found and did is told until the app closes (docs/modules/small-gaps.md →
4. Pictures). Same background-thread pattern as `assistant/vectors.py`."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from threading import Lock, Thread
from uuid import UUID

from django.db import close_old_connections, connection, transaction

from apps.media import adapters, errors, selectors
from apps.media.services.check import Outcome, Step, check_all
from apps.media.services.repair import repair
from apps.sync import services as sync
from shared.privacy import PrivacyMode
from shared.text import counted_number

logger = logging.getLogger("media.check_run")
CHECKED_MESSAGE = "Đã kiểm tra kỹ xong."
STOPPED_MESSAGE = "Việc kiểm tra dừng giữa chừng. Bấm lại để làm tiếp."
FINE_MESSAGE = "Các ảnh này đã ổn, không cần sửa gì."


class RunState(StrEnum):
    IDLE = "idle"  # nothing was started since the app opened
    CHECKING = "checking"
    REPAIRING = "repairing"
    DONE = "done"
    STOPPED = "stopped"


_WORKING = (RunState.CHECKING, RunState.REPAIRING)


@dataclass
class Run:
    """The last long work, of all pictures it met: ids only. `check_progress` gives each mode its
    part of it."""

    state: RunState = RunState.IDLE
    # What a repair was asked for. A thorough check covers every picture and is no secret.
    mode: PrivacyMode = PrivacyMode.PUBLIC
    checked: int = 0
    total: int = 0
    outcomes: dict[UUID, Outcome] = field(default_factory=dict)
    ending: str = ""  # what is said when it ended, whatever the mode


@dataclass(frozen=True)
class Progress:
    state: RunState
    checked: int | None  # None without the PIN, or when nothing works
    total: int | None
    message: str  # how the last one ended

    @property
    def is_working(self) -> bool:
        return self.state in _WORKING


_LOCK = Lock()  # over `_run`, the object in it included
_run = Run()


def start_check() -> None:
    """ "Kiểm tra kỹ" """
    sync.require_turned_on()
    _start(RunState.CHECKING, check_all())


def start_repair(*, mode: PrivacyMode, only_nsfw: bool = False) -> None:
    """ "Sửa những ảnh sửa được", of what this mode shows."""
    sync.require_turned_on()
    adapters.media_folder()  # no folder, or gone: said at once
    _start(RunState.REPAIRING, repair(mode=mode, only_nsfw=only_nsfw), mode=mode)


def _start(
    state: RunState, steps: Iterator[Step], *, mode: PrivacyMode = PrivacyMode.PUBLIC
) -> None:
    """Refused at once while another one works; begun once the request's transaction holds."""
    with _LOCK:
        _refuse_if_working()
    transaction.on_commit(partial(_begin, state, steps, mode=mode))


def _refuse_if_working() -> None:
    if _run.state in _WORKING:
        raise errors.CheckRunning


def _begin(
    state: RunState, steps: Iterator[Step], *, mode: PrivacyMode = PrivacyMode.PUBLIC
) -> None:
    global _run
    with _LOCK:
        _refuse_if_working()
        before, _run = _run, Run(state, mode)
        run = _run
    try:
        _spawn(run, steps)
    except RuntimeError:  # no thread to be had: a later press may try again
        with _LOCK:
            _run = before
        raise


def _spawn(run: Run, steps: Iterator[Step]) -> None:
    Thread(target=work, args=(run, steps), name="pv-media-check", daemon=True).start()


def work(run: Run, steps: Iterable[Step]) -> None:
    """The worker. However it ends, another one may start afterwards."""
    state = RunState.STOPPED
    ending = STOPPED_MESSAGE
    try:
        try:
            close_old_connections()
            for step in steps:
                _note(run, step)
        finally:
            close_old_connections()
            connection.close()
        state = RunState.DONE
        ending = CHECKED_MESSAGE if run.state is RunState.CHECKING else ""
    except sync.SyncError as error:
        ending = error.public_message
        logger.warning("work on pictures stopped (%s)", type(error).__name__)
    except Exception as error:
        # The original message may hold local paths or private data.
        logger.error("work on pictures stopped (%s)", type(error).__name__)
    finally:
        with _LOCK:
            run.state, run.ending = state, ending


def _note(run: Run, step: Step) -> None:
    with _LOCK:
        run.checked, run.total = step.done, step.total
        if step.media_id is not None and step.outcome is not None:
            run.outcomes[step.media_id] = step.outcome


def check_progress(*, mode: PrivacyMode, only_nsfw: bool = False) -> Progress:
    """The long work as a page of this mode may tell it: its numbers only with the PIN, since
    they count every picture, and of what was mended only the pictures this mode shows.

    Without the PIN a repair started with it looks like a thorough check that ends well:
    "Đang sửa…", or that it stopped, beside "không thấy ảnh nào thiếu hay hỏng" would tell of
    hidden pictures."""
    with _LOCK:
        run = replace(_run, outcomes=dict(_run.outcomes))
    has_pin = mode is PrivacyMode.PRIVATE
    is_disguised = run.mode is PrivacyMode.PRIVATE and not has_pin
    if run.state in _WORKING:
        state = RunState.CHECKING if is_disguised else run.state
        counts = has_pin and run.total > 0
        return Progress(state, run.checked if counts else None, run.total if counts else None, "")
    outcomes = run.outcomes
    if outcomes:
        shown = selectors.images_to_check(mode=mode, only_nsfw=only_nsfw)
        of_mode = set(shown.values_list("pk", flat=True))
        outcomes = {pk: outcome for pk, outcome in outcomes.items() if pk in of_mode}
    told = _told(list(outcomes.values()))
    if is_disguised:
        return Progress(RunState.DONE, None, None, told or CHECKED_MESSAGE)
    return Progress(run.state, None, None, " ".join(filter(None, (told, run.ending))))


def _told(outcomes: list[Outcome]) -> str:
    mended = outcomes.count(Outcome.MENDED)
    no_room = outcomes.count(Outcome.NO_ROOM)
    left = outcomes.count(Outcome.NOT_MENDED) + no_room
    parts = []
    if mended:
        parts.append(f"Đã sửa {counted_number(mended)} ảnh.")
    if left:
        parts.append(f"{counted_number(left)} ảnh chưa sửa được.")
    if no_room:
        parts.append(selectors.LOW_DISK_NOTE)
    if outcomes and not parts:
        parts.append(FINE_MESSAGE)
    return " ".join(parts)
