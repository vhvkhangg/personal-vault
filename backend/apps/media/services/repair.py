""" "Sửa những ảnh sửa được": put a missing or damaged file back from its good copy, the same sealed
bytes (docs/modules/small-gaps.md → 4. Pictures). The only code that replaces a file in
`PV-Media`, and only after reading it and finding that it does not open. It deletes nothing."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from functools import partial
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.services import copies
from apps.media.services.check import (
    CheckState,
    Home,
    Line,
    Outcome,
    Step,
    forget_verdict,
    good_copy_here,
    note_verdict,
    quick_look,
)
from apps.sync import services as sync
from shared.privacy import PrivacyMode

logger = logging.getLogger("media.repair")


def repair(*, mode: PrivacyMode, only_nsfw: bool = False) -> Iterator[Step]:
    """Mend what this mode shows, picture by picture. A `SyncError` (the folder went, no key)
    ends it: every later file would fail the same way."""
    look = quick_look(mode=mode, only_nsfw=only_nsfw)
    if not look.drive_seen:  # it was there when the work was asked for
        raise sync.SyncFolderFailed
    by_picture: dict[UUID, list[Line]] = {}
    for line in look.lines:
        if line.state is not CheckState.STILL_COMING:  # in no home yet: nothing to copy
            by_picture.setdefault(line.row.pk, []).append(line)

    def is_still_shown(media_id: UUID) -> bool:
        rows = selectors.images_to_check(mode=mode, only_nsfw=only_nsfw)
        return rows.filter(pk=media_id).exists()

    for done, (media_id, lines) in enumerate(by_picture.items(), start=1):
        still_shown = partial(is_still_shown, media_id)
        outcomes = [mend_file(line, is_still_shown=still_shown) for line in lines]
        worst = max(outcomes, key=lambda outcome: outcome.value)
        yield Step(done, len(by_picture), media_id, worst)


def mend_file(line: Line, *, is_still_shown: Callable[[], bool]) -> Outcome:
    """Look at both files again, now, and write at most one. `is_still_shown` is asked right
    before a write: a picture deleted for good meanwhile must not come back."""
    try:
        return _mend_file(line, is_still_shown=is_still_shown)
    except (OSError, ValueError) as error:  # its text may hold a path
        logger.warning("image %s not mended (%s)", line.row.pk, type(error).__name__)
        return Outcome.NOT_MENDED


@sensitive_variables()
def _mend_file(line: Line, *, is_still_shown: Callable[[], bool]) -> Outcome:
    here, rel = adapters.local_pictures(), copies.path_of(line.row, small=line.small)
    here.has(rel)  # a folder or a link in its place is refused before anything is read
    good = good_copy_here(line.row, small=line.small)
    if good is not None:
        return _mend_drive(line, good, is_still_shown=is_still_shown)
    if line.here is not None:  # else the page would go on saying that this machine has it
        note_verdict(Home.HERE, rel, line.here, is_good=False)
    folder = adapters.media_folder()
    if not folder.has(rel):
        return Outcome.NOT_MENDED
    if not here.has_room():
        return Outcome.NO_ROOM  # nothing is downloaded that could not be kept
    return _keep_from_drive(line, folder.read(rel), is_still_shown=is_still_shown)


@sensitive_variables()
def _mend_drive(line: Line, good: bytes, *, is_still_shown: Callable[[], bool]) -> Outcome:
    """The copy here is good and stays as it is. Google Drive's file is written only when it is
    missing or does not open."""
    rel = copies.path_of(line.row, small=line.small)
    forget_verdict(Home.HERE, rel)
    # Held from reading the file until it is written: always the folder of that moment, and
    # "Đổi thư mục" waits for one file at most.
    with sync.using_folder():
        folder = adapters.media_folder()
        is_there = folder.has(rel)
        there = folder.read(rel) if is_there else b""
        if there == good:  # mended by the other machine, or never damaged
            forget_verdict(Home.DRIVE, rel)
            return Outcome.FINE
        if is_there and _opens(there):  # never replaced, and no reason to change the one here
            _note_bad_on_drive(line, rel)
            return Outcome.NOT_MENDED
        if not is_still_shown():
            return Outcome.FINE
        write = folder.replace if is_there else folder.write_new
        write(rel, good)
    forget_verdict(Home.DRIVE, rel)
    return Outcome.MENDED


def _note_bad_on_drive(line: Line, rel: str) -> None:
    """So that the look lists what a repair opened and could not mend."""
    logger.info("image %s on the sync folder is not good", line.row.pk)
    if line.on_drive is not None:
        note_verdict(Home.DRIVE, rel, line.on_drive, is_good=False)


def _opens(sealed: bytes) -> bool:
    """Whether a key of this machine opens it, whatever is in it: less than good, and enough to
    never be replaced."""
    try:
        sync.open_secret(sealed)
    except sync.SecretCannotOpen:
        return False
    return True


@sensitive_variables()
def _keep_from_drive(line: Line, sealed: bytes, *, is_still_shown: Callable[[], bool]) -> Outcome:
    """The copy here is missing or damaged: it becomes Google Drive's, when that one is good."""
    rel = copies.path_of(line.row, small=line.small)
    try:
        copies.open_checked(line.row, sealed, small=line.small)
    except errors.MediaCannotOpen:
        _note_bad_on_drive(line, rel)
        return Outcome.NOT_MENDED
    forget_verdict(Home.DRIVE, rel)
    if not is_still_shown():
        return Outcome.FINE
    if not adapters.local_pictures().keep(rel, sealed):
        return Outcome.NO_ROOM
    forget_verdict(Home.HERE, rel)
    return Outcome.MENDED
