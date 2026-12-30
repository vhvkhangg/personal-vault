""" "Kiểm tra ảnh": which of the files of each picture are missing or damaged, on this machine and
on Google Drive (docs/modules/small-gaps.md → 4. Pictures). It writes nothing; `repair` does.

A file is good when `copies.open_checked` takes it. Nothing here opens a file on Google Drive:
that could download all of them."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, StrEnum, auto
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.models import Media
from apps.media.services import copies
from apps.sync import services as sync
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

logger = logging.getLogger("media.check")
NEW_FOR = timedelta(days=1)  # Google Drive may still be downloading the files of a new picture
MAX_LINES = 200  # what a page or an answer lists; it counts the rest


class Home(StrEnum):
    HERE = "here"
    DRIVE = "drive"


class CheckState(StrEnum):
    NO_GOOD_COPY = "no_good_copy"
    MISSING_ON_DRIVE = "missing_on_drive"
    DAMAGED_ON_DRIVE = "damaged_on_drive"
    DAMAGED_HERE = "damaged_here"
    MISSING_HERE = "missing_here"
    STILL_COMING = "still_coming"  # a new picture, in neither home yet


_HOMES = {
    CheckState.MISSING_ON_DRIVE: Home.DRIVE,
    CheckState.DAMAGED_ON_DRIVE: Home.DRIVE,
    CheckState.DAMAGED_HERE: Home.HERE,
    CheckState.MISSING_HERE: Home.HERE,
}
_WORST_FIRST = {
    CheckState.NO_GOOD_COPY: 0,
    CheckState.MISSING_ON_DRIVE: 1,
    CheckState.DAMAGED_ON_DRIVE: 1,
    CheckState.DAMAGED_HERE: 2,
    CheckState.MISSING_HERE: 3,
    CheckState.STILL_COMING: 4,
}


@dataclass(frozen=True)
class Line:
    """One file that is not as it should be."""

    row: Media  # with the name of its entry
    small: bool
    state: CheckState
    here: adapters.FileStamp | None  # the two files as the look saw them
    on_drive: adapters.FileStamp | None

    @property
    def home(self) -> Home | None:
        """Where the wrong file is; None for both."""
        return _HOMES.get(self.state)

    @property
    def in_trash(self) -> bool:
        return self.row.deleted_at is not None or self.row.entry.deleted_at is not None


@dataclass(frozen=True)
class Look:
    pictures: int
    lines: tuple[Line, ...]
    drive_seen: bool
    problem: str = ""  # why Google Drive was not looked at, or no file can be opened

    def count(self, state: CheckState) -> int:
        """How many pictures: one with two such files counts once."""
        return len({line.row.pk for line in self.lines if line.state is state})

    @property
    def can_mend(self) -> bool:
        return not self.problem and any(line.home is not None for line in self.lines)


class Outcome(Enum):
    """What a repair did for a file; the greatest one of its files is that of a picture."""

    FINE = auto()  # nothing to do any more, or not the owner's to see any more
    MENDED = auto()
    NOT_MENDED = auto()
    NO_ROOM = auto()


@dataclass(frozen=True)
class Step:
    """One picture of a long work is done."""

    done: int
    total: int
    media_id: UUID | None = None
    outcome: Outcome | None = None


# What opening a file showed, for as long as the app runs: whether it is good, and the stamp the
# file then had, since a file with another one is another file. Ids only, and of every picture:
# only `quick_look`, by the rows of its mode, gives any of it out.
_verdicts: dict[tuple[Home, str], tuple[adapters.FileStamp, bool]] = {}


def note_verdict(home: Home, rel: str, stamp: adapters.FileStamp, *, is_good: bool) -> None:
    _verdicts[home, rel] = (stamp, is_good)


def forget_verdict(home: Home, rel: str) -> None:
    """The file is good now. It may have the stamp it had when it was not: another program held
    it for a moment, or its key came later."""
    _verdicts.pop((home, rel), None)


def _verdict(home: Home, rel: str, stamp: adapters.FileStamp) -> bool | None:
    known = _verdicts.get((home, rel))
    return known[1] if known is not None and known[0] == stamp else None


@sensitive_variables()
def good_copy_here(row: Media, *, small: bool) -> bytes | None:
    """The sealed copy on this machine, only when it is good. A `SyncError` says that nothing can
    be told now, for example a key store that Windows does not open: never that it is damaged."""
    here, rel = adapters.local_pictures(), copies.path_of(row, small=small)
    try:
        if not here.has(rel):
            return None
        sealed = here.read(rel)
        copies.open_checked(row, sealed, small=small)
    except (OSError, ValueError, errors.MediaCannotOpen) as error:
        logger.info("copy of image %s is not good (%s)", row.pk, type(error).__name__)
        return None
    return sealed


def _is_good_here(row: Media, stamp: adapters.FileStamp, *, small: bool) -> bool:
    rel = copies.path_of(row, small=small)
    is_good = _verdict(Home.HERE, rel, stamp)
    if is_good is None:
        is_good = good_copy_here(row, small=small) is not None
        note_verdict(Home.HERE, rel, stamp, is_good=is_good)
    return is_good


def _looks_good(home: Home, rel: str, stamp: adapters.FileStamp | None) -> bool:
    return stamp is not None and stamp.size > 0 and _verdict(home, rel, stamp) is not False


def _state_of(
    row: Media,
    *,
    small: bool,
    here: adapters.FileStamp | None,
    drive: adapters.FileStamp | None,
    now: datetime,
) -> CheckState | None:
    rel = copies.path_of(row, small=small)
    good_here = _looks_good(Home.HERE, rel, here)
    good_there = _looks_good(Home.DRIVE, rel, drive)
    if good_here and here is not None and drive is not None and here.size != drive.size:
        # One of them is wrong. Opening the one here tells which.
        good_here = _is_good_here(row, here, small=small)
        good_there = good_there and not good_here
    match good_here, good_there:
        case True, True:
            return None
        case True, False:
            return CheckState.MISSING_ON_DRIVE if drive is None else CheckState.DAMAGED_ON_DRIVE
        case False, True:
            return CheckState.MISSING_HERE if here is None else CheckState.DAMAGED_HERE
    if here is None and drive is None and now - row.created_at < NEW_FOR:
        return CheckState.STILL_COMING
    return CheckState.NO_GOOD_COPY


def _state_here(row: Media, *, small: bool, here: adapters.FileStamp | None) -> CheckState | None:
    """Without a look at Google Drive nothing is said of it."""
    if _looks_good(Home.HERE, copies.path_of(row, small=small), here):
        return None
    return CheckState.MISSING_HERE if here is None else CheckState.DAMAGED_HERE


def _files_on_drive() -> tuple[dict[str, adapters.FileStamp] | None, str]:
    """The files, or None and why there are none to look at."""
    try:
        sync.require_turned_on()
        return adapters.media_folder().files(), ""
    except sync.SyncError as error:
        return None, error.public_message
    except OSError as error:
        logger.warning("sync picture folder could not be read (%s)", type(error).__name__)
        return None, sync.SyncFolderFailed.public_message


def _order(line: Line) -> tuple[object, ...]:
    name = getattr(line.row, vault_reads.PRIMARY_NAME, None) or ""
    return _WORST_FIRST[line.state], vietnamese_sort_key(name), line.row.pk, line.small


def quick_look(*, mode: PrivacyMode, only_nsfw: bool = False) -> Look:
    """By names and sizes, and what this app already found out by opening files here."""
    # The rows first: the files of a picture are written before its row.
    rows = list(selectors.images_to_check(mode=mode, only_nsfw=only_nsfw))
    kept = adapters.local_pictures().files()
    there, problem = _files_on_drive()
    now = vault.clock.now()
    lines = []
    for row in rows:
        for small in (False, True):
            rel = copies.path_of(row, small=small)
            here, drive = kept.get(rel), None if there is None else there.get(rel)
            try:
                state = (
                    _state_here(row, small=small, here=here)
                    if there is None
                    else _state_of(row, small=small, here=here, drive=drive, now=now)
                )
            except sync.SyncError as error:  # no key to open with: no word on this file
                problem = error.public_message
                continue
            if state is not None:
                lines.append(Line(row, small, state, here, drive))
    return Look(len(rows), tuple(sorted(lines, key=_order)), there is not None, problem)


def check_all() -> Iterator[Step]:
    """ "Kiểm tra kỹ": open every file kept here, of every picture whatever the mode; the look of
    each mode then shows its part. A file that the disk cannot read counts as damaged."""
    sync.require_turned_on()
    # What a repair found on Drive may have changed for the better: a key file came.
    for home, rel in list(_verdicts):  # a copy: a page may add one meanwhile
        if home is Home.DRIVE:
            _verdicts.pop((home, rel), None)
    rows = list(selectors.images_to_check(mode=PrivacyMode.PRIVATE))
    kept = adapters.local_pictures().files()
    for done, row in enumerate(rows, start=1):
        for small in (False, True):
            rel = copies.path_of(row, small=small)
            stamp = kept.get(rel)
            if stamp is not None:
                is_good = good_copy_here(row, small=small) is not None
                note_verdict(Home.HERE, rel, stamp, is_good=is_good)
        yield Step(done, len(rows))
