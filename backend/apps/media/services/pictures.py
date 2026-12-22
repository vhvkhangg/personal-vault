"""Validate and seal uploads, record image changes, and open visible pictures."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.models import ContentType, Media
from apps.media.services import copies, keys
from apps.sync import services as sync
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.hide_guards import pending_hide
from shared.privacy import PrivacyMode

logger = logging.getLogger("media.pictures")
MAX_FILE_SIZE = 30 * 1024**2
MAX_UPLOAD_SIZE = 200 * 1024**2
MAX_UPLOAD_FILES = 10


def check_upload_size(content_length: int | None) -> None:
    if content_length is not None and content_length > MAX_UPLOAD_SIZE:
        raise errors.UploadTooLarge


@dataclass(frozen=True)
class _Prepared:
    file: UploadedFile[bytes]
    facts: adapters.PictureFacts
    digest: str
    size: int
    small: bytes


@sensitive_variables()
def _prepare(
    entry_id: UUID, *, mode: PrivacyMode, files: Sequence[UploadedFile[bytes]]
) -> list[_Prepared]:
    prepared: list[_Prepared] = []
    seen: set[str] = set()
    for file in files:
        name = file.name or ""
        if (file.size or 0) > MAX_FILE_SIZE:
            raise errors.PictureTooBig(name)
        file.seek(0)
        data = file.read(MAX_FILE_SIZE + 1)
        file.seek(0)
        if len(data) > MAX_FILE_SIZE:
            raise errors.PictureTooBig(name)
        try:
            facts = adapters.inspect(data)
        except errors.FileError as error:
            raise type(error)(name) from None
        digest = sha256(data).hexdigest()
        if digest in seen:
            raise errors.DuplicatePicture(name)
        duplicate = selectors.duplicate_error(entry_id, digest, mode=mode)
        if duplicate is not None:
            raise duplicate(name)
        try:
            small = adapters.small_picture(data)
        except errors.DamagedPicture:
            raise errors.DamagedPicture(name) from None
        seen.add(digest)
        prepared.append(_Prepared(file, facts, digest, len(data), small))
    return prepared


@sensitive_variables()
def _seal_pictures(
    entry_id: UUID,
    prepared: Sequence[_Prepared],
    *,
    mode: PrivacyMode,
    private: bool,
    now: datetime,
) -> list[Media]:
    folder = adapters.media_folder()
    rows = []
    try:
        key, identity = keys.own_key(folder=folder, mode=mode)
        for picture in prepared:
            row = Media(
                entry_id=entry_id, is_private=private, key=key, sha256=picture.digest,
                content_type=picture.facts.content_type, size=picture.size,
                width=picture.facts.width, height=picture.facts.height, created_at=now,
            )  # fmt: skip
            data = picture.file.read()
            for content, small in ((data, False), (picture.small, True)):
                sealed = adapters.key_cipher.encrypt(content, identity=identity)
                folder.write_new(copies.path_of(row, small=small), sealed)
                copies.keep(row, sealed, small=small)
            rows.append(row)
    except OSError:
        raise sync.SyncFolderFailed from None
    return rows


def add_media(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    files: Sequence[UploadedFile[bytes]],
    private: bool,
    now: datetime | None = None,
) -> list[Media]:
    vault_reads.get_entry(entry_id, mode=mode)
    if private and mode is not PrivacyMode.PRIVATE:
        raise vault.PrivateRecordNeedsPrivateMode
    if not files:
        raise errors.NoPicture
    if len(files) > MAX_UPLOAD_FILES:
        raise errors.TooManyFiles
    check_upload_size(sum(file.size or 0 for file in files))
    if mode is not PrivacyMode.PRIVATE:
        # A missing key takes precedence over any exact match in this entry.
        folder = adapters.media_folder()
        if not folder.exists(keys.key_path(sync.machine_key_id())):
            raise errors.MediaKeyMissing
    prepared = _prepare(entry_id, mode=mode, files=files)
    check_upload_size(sum(picture.size for picture in prepared))
    # From choosing the folder until the rows are committed: were the folder changed between, the
    # only copy of a picture would stay behind in the old one. Callers open no transaction.
    with sync.using_folder():
        rows = _seal_pictures(
            entry_id, prepared, mode=mode, private=private, now=now or vault.clock.now()
        )
        with transaction.atomic():
            vault_reads.get_entry(entry_id, mode=mode)
            rows[0].is_primary = not private and selectors.main_image(entry_id, mode=mode) is None
            for row, picture in zip(rows, prepared, strict=True):
                try:
                    with transaction.atomic():
                        vault.insert_record(row)
                except IntegrityError:
                    duplicate = selectors.duplicate_error(entry_id, row.sha256, mode=mode)
                    if duplicate is not None:
                        raise duplicate(picture.file.name or "") from None
                    raise
    return rows


def check_primary_and_private(*, primary: bool, private: bool) -> None:
    if primary and private:
        raise errors.PrivateNotPrimary


@transaction.atomic
def change_media(
    media_id: UUID, *, mode: PrivacyMode, primary: bool | None, private: bool | None
) -> Media:
    row = selectors.get_media(media_id, mode=mode)
    desired_private = row.is_private if private is None else private
    desired_primary = (row.is_primary and not desired_private) if primary is None else primary
    check_primary_and_private(primary=desired_primary, private=desired_private)
    if (
        mode is PrivacyMode.PRIVATE
        and not desired_private
        and pending_hide(row.pk, entity=Media._meta.label_lower) is not None
    ):
        raise errors.MediaUnhideWaitsForHide
    if (row.is_primary, row.is_private) == (desired_primary, desired_private):
        return row
    if desired_primary and not row.is_primary:
        previous = selectors.main_image(row.entry_id, mode=mode)
        if previous is not None:
            previous.is_primary = False
            vault.save_record(previous, fields=("is_primary",))
    row.is_primary = desired_primary
    row.is_private = desired_private
    vault.save_record(row, fields=("is_primary", "is_private"))
    return row


def set_primary(media_id: UUID, *, mode: PrivacyMode, primary: bool) -> Media:
    return change_media(media_id, mode=mode, primary=primary, private=None)


def set_private(media_id: UUID, *, mode: PrivacyMode, private: bool) -> Media:
    return change_media(media_id, mode=mode, primary=None, private=private)


@transaction.atomic
def delete_media(media_id: UUID, *, mode: PrivacyMode) -> None:
    vault.delete_record(selectors.get_media(media_id, mode=mode))


@dataclass(frozen=True)
class Picture:
    data: bytes
    content_type: str


@sensitive_variables()
def _open_picture(row: Media, *, mode: PrivacyMode, small: bool) -> bytes:
    """From the copy here, else from the sync folder, whose answer is then the owner's."""
    here = copies.read_here(row, small=small)
    if here is not None:
        try:
            return copies.open_checked(row, here, small=small, folder=None, mode=mode)
        except (errors.MediaFileMissing, errors.MediaCannotOpen, sync.SyncError) as error:
            logger.info("copy of image %s did not open (%s)", row.pk, type(error).__name__)
    folder = adapters.media_folder()
    try:
        sealed = folder.read(copies.path_of(row, small=small))
    except FileNotFoundError:
        raise errors.MediaFileMissing from None
    except OSError:
        raise errors.MediaCannotOpen from None
    data = copies.open_checked(row, sealed, small=small, folder=folder, mode=mode)
    if sealed != here:  # the same bytes: the copy is fine, only its key was not kept
        copies.keep(row, sealed, small=small)
    return data


@sensitive_variables()
def _read_picture(row: Media, *, mode: PrivacyMode, small: bool) -> Picture:
    sync.machine_key_id()  # `NotSetUp` first, also for a picture kept here
    data = _open_picture(row, mode=mode, small=small)
    try:
        content_type = ContentType.WEBP if small else ContentType(row.content_type)
    except ValueError:
        raise errors.MediaCannotOpen from None
    return Picture(data, content_type)


def read_picture(media_id: UUID, *, mode: PrivacyMode, small: bool) -> Picture:
    return _read_picture(selectors.get_media(media_id, mode=mode), mode=mode, small=small)


def picture_problem(media: Media) -> str | None:
    try:
        _read_picture(media, mode=PrivacyMode.PRIVATE, small=True)
    except (
        errors.MediaFileMissing,
        errors.MediaCannotOpen,
        sync.NotSetUp,
        sync.NoSyncFolder,
        sync.SyncFolderFailed,
    ) as error:
        return error.public_message
    return None
