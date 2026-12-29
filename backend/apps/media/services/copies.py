"""This machine's own copy of every picture, sealed as in the sync folder: kept on upload, on
opening and in the background (docs/modules/media.md → S6b).

A copy that cannot be kept never fails what the owner was doing: the page counts it as not
here, and the next run tries again."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.models import Media
from apps.sync import services as sync
from apps.vault import services as vault
from shared.privacy import PrivacyMode

logger = logging.getLogger("media.copies")
RUN_SECONDS = 5 * 60
MEDIA_ENTITY = Media._meta.label_lower


def path_of(row: Media, *, small: bool) -> str:
    """The name of one of the image's two files, the same here and in the sync folder."""
    return adapters.small_path(row) if small else adapters.original_path(row)


@sensitive_variables()
def open_checked(row: Media, sealed: bytes, *, small: bool) -> bytes:
    """The picture in `sealed`, and for an original only the one of this image."""
    try:
        data = sync.open_secret(sealed)
    except sync.SecretCannotOpen:
        raise errors.MediaCannotOpen from None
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


def _keep_from(folder: adapters.MediaFolder, row: Media, *, small: bool) -> None:
    try:
        sealed = folder.read(path_of(row, small=small))
        open_checked(row, sealed, small=small)
    except FileNotFoundError:
        return  # not in the folder yet: no news, the page counts it
    except (OSError, sync.SyncError, errors.MediaCannotOpen) as error:
        logger.warning("image %s not copied here (%s)", row.pk, type(error).__name__)
        return
    keep(row, sealed, small=small)


def keep_pictures() -> None:
    """Copy the pictures missing here from the sync folder, for at most five minutes. It only
    reads that folder and never holds it, so the owner can change it meanwhile: each file comes
    from the folder in use at that moment, and `open_checked` refuses a wrong one."""
    try:
        sync.require_turned_on()
    except sync.NotSetUp:
        return
    started = adapters.monotonic()
    here = adapters.local_pictures()
    kept = here.names()
    for row in selectors.every_image(mode=PrivacyMode.PRIVATE):
        for small in (True, False):
            if path_of(row, small=small) in kept:
                continue
            if adapters.monotonic() - started >= RUN_SECONDS or not here.has_room():
                return
            try:
                folder = adapters.media_folder()
            except sync.SyncError:
                return  # none chosen, or gone: the sync itself already told the owner
            _keep_from(folder, row, small=small)


def _group_by_id(names: Iterable[str]) -> dict[UUID, list[str]]:
    grouped: dict[UUID, list[str]] = {}
    for rel in sorted(names):
        media_id = adapters.picture_id(rel)
        if media_id is not None:
            grouped.setdefault(media_id, []).append(rel)
    return grouped


def _delete_from_drive(media_id: UUID, rels: Sequence[str]) -> bool:
    all_gone = True
    for rel in rels:
        try:
            adapters.media_folder().delete(rel)
        except (sync.SyncError, OSError, ValueError) as error:
            logger.warning(
                "deleted image %s file not removed from sync folder (%s)",
                media_id,
                type(error).__name__,
            )
            all_gone = False
    return all_gone


def delete_files_of_deleted(*, now: datetime | None = None) -> None:
    """Remove files of images with a final delete from Drive first, then this machine
    (docs/modules/media.md → Deleted for good). Never touches files without a final
    delete or whose row exists, and never holds the sync folder."""
    try:
        sync.require_turned_on()
    except sync.NotSetUp:
        return
    try:
        folder = adapters.media_folder()
        drive_names = folder.names()
    except sync.SyncError:
        return
    except OSError as error:
        logger.warning("sync picture folder could not be read (%s)", type(error).__name__)
        return
    here = adapters.local_pictures()
    try:
        local_names = here.names()
    except OSError as error:
        logger.warning("local picture folder could not be read (%s)", type(error).__name__)
        return
    drive_by_id = _group_by_id(drive_names)
    local_by_id = _group_by_id(local_names)
    candidates = set(drive_by_id) | set(local_by_id)
    if not candidates:
        return
    without_row = candidates - selectors.existing_image_ids(candidates, mode=PrivacyMode.PRIVATE)
    if not without_row:
        return
    to_delete = sync.deleted_ids(MEDIA_ENTITY, without_row, now=now or vault.clock.now())
    if not to_delete:
        return
    for media_id in sorted(to_delete):
        if selectors.existing_image_ids((media_id,), mode=PrivacyMode.PRIVATE):
            continue
        drive_rels = drive_by_id.get(media_id, ())
        if drive_rels and not _delete_from_drive(media_id, drive_rels):
            continue
        for rel in local_by_id.get(media_id, ()):
            try:
                here.delete(rel)
            except (OSError, ValueError) as error:
                logger.warning(
                    "copy of deleted image %s not removed (%s)",
                    media_id,
                    type(error).__name__,
                )
