"""This machine's own copy of every picture, sealed as in the sync folder: kept on upload, on
opening and in the background (docs/modules/media.md → S6b).

A copy that cannot be kept never fails what the owner was doing: the page counts it as not
here, and the next run tries again."""

from __future__ import annotations

import logging
from hashlib import sha256
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.models import Media
from apps.media.services import keys
from apps.sync import services as sync
from shared.privacy import PrivacyMode

logger = logging.getLogger("media.copies")
RUN_SECONDS = 5 * 60


def path_of(row: Media, *, small: bool) -> str:
    """The name of one of the image's two files, the same here and in the sync folder."""
    return adapters.small_path(row) if small else adapters.original_path(row)


@sensitive_variables()
def open_checked(
    row: Media,
    sealed: bytes,
    *,
    small: bool,
    folder: adapters.MediaFolder | None,
    mode: PrivacyMode,
) -> bytes:
    """The picture in `sealed`, and for an original only the one of this image."""
    data = keys.open_sealed(sealed, key_id=row.key, folder=folder, mode=mode)
    if not small and sha256(data).hexdigest() != row.sha256:
        raise errors.MediaCannotOpen
    return data


def read_here(row: Media, *, small: bool) -> bytes | None:
    """The sealed copy on this machine; None when there is none to use."""
    try:
        return adapters.local_pictures().read(path_of(row, small=small))
    except FileNotFoundError:
        return None
    except OSError as error:  # the sync folder may still have it
        logger.warning("copy of image %s could not be read (%s)", row.pk, type(error).__name__)
        return None


def keep(row: Media, sealed: bytes, *, small: bool) -> None:
    try:
        adapters.local_pictures().keep(path_of(row, small=small), sealed)
    except OSError as error:
        logger.warning("copy of image %s not kept (%s)", row.pk, type(error).__name__)


def _key_opens(key_id: UUID, *, folder: adapters.MediaFolder) -> bool:
    try:
        return keys.can_open(key_id, folder=folder, mode=PrivacyMode.PRIVATE)
    except sync.SyncError as error:
        logger.warning("image key %s could not be tried (%s)", key_id, type(error).__name__)
        return False


def _keep_from(folder: adapters.MediaFolder, row: Media, *, small: bool) -> None:
    try:
        sealed = folder.read(path_of(row, small=small))
        open_checked(row, sealed, small=small, folder=folder, mode=PrivacyMode.PRIVATE)
    except FileNotFoundError:
        return  # not in the folder yet: no news, the page counts it
    except (OSError, sync.SyncError, errors.MediaFileMissing, errors.MediaCannotOpen) as error:
        logger.warning("image %s not copied here (%s)", row.pk, type(error).__name__)
        return
    keep(row, sealed, small=small)


def keep_pictures() -> None:
    """Copy the pictures missing here from the sync folder, for at most five minutes. It only
    reads that folder and never holds it, so the owner can change it meanwhile: each file comes
    from the folder in use at that moment, and `open_checked` refuses a wrong one."""
    try:
        sync.machine_key_id()
    except sync.NotSetUp:
        return
    started = adapters.monotonic()
    here = adapters.local_pictures()
    kept = here.names()
    # A picture whose key does not open is not read at all: it would come again at every run.
    opens: dict[UUID, bool] = {}
    for row in selectors.every_image(mode=PrivacyMode.PRIVATE):
        for small in (True, False):
            if path_of(row, small=small) in kept or not opens.get(row.key, True):
                continue
            if adapters.monotonic() - started >= RUN_SECONDS or not here.has_room():
                return
            try:
                folder = adapters.media_folder()
            except sync.SyncError:
                return  # none chosen, or gone: the sync itself already told the owner
            if row.key not in opens:
                opens[row.key] = _key_opens(row.key, folder=folder)
            if opens[row.key]:
                _keep_from(folder, row, small=small)
