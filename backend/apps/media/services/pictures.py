"""Validate and seal uploads, record image changes, and open visible pictures."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.models import CAPTION_MAX_LENGTH, ContentType, Media
from apps.media.services import copies
from apps.sync import services as sync
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode

logger = logging.getLogger("media.pictures")
MAX_FILE_SIZE = 30 * 1024**2
MAX_UPLOAD_SIZE = 200 * 1024**2
MAX_UPLOAD_FILES = 10
MEDIA_FIELDS = frozenset({"is_primary", "caption"})


def clean_caption(value: object) -> str:
    if not isinstance(value, str):
        raise errors.InvalidMediaValue
    cleaned = " ".join(unicodedata.normalize("NFC", value).split())
    if len(cleaned) > CAPTION_MAX_LENGTH:
        raise errors.CaptionTooLong
    return cleaned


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
        if selectors.has_picture(entry_id, digest, mode=mode):
            raise errors.DuplicatePicture(name)
        if selectors.has_trashed_picture(entry_id, digest, mode=mode):
            raise errors.PictureInTrash(name)
        try:
            small = adapters.small_picture(data)
        except errors.DamagedPicture:
            raise errors.DamagedPicture(name) from None
        seen.add(digest)
        prepared.append(_Prepared(file, facts, digest, len(data), small))
    return prepared


@sensitive_variables()
def _seal_pictures(
    entry_id: UUID, prepared: Sequence[_Prepared], *, caption: str, now: datetime
) -> list[Media]:
    folder = adapters.media_folder()
    rows = []
    try:
        for picture in prepared:
            row = Media(
                entry_id=entry_id, caption=caption, sha256=picture.digest,
                content_type=picture.facts.content_type, size=picture.size,
                width=picture.facts.width, height=picture.facts.height, created_at=now,
            )  # fmt: skip
            data = picture.file.read()
            for content, small in ((data, False), (picture.small, True)):
                sealed = sync.seal_secret(content)
                folder.write_new(copies.path_of(row, small=small), sealed)
                copies.keep(row, sealed, small=small)
            rows.append(row)
    except OSError:
        raise sync.SyncFolderFailed from None
    return rows


@sensitive_variables()
def add_media(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    files: Sequence[UploadedFile[bytes]],
    caption: str = "",
    now: datetime | None = None,
) -> list[Media]:
    vault_reads.get_entry(entry_id, mode=mode)
    cleaned_caption = clean_caption(caption)
    if not files:
        raise errors.NoPicture
    if len(files) > MAX_UPLOAD_FILES:
        raise errors.TooManyFiles
    check_upload_size(sum(file.size or 0 for file in files))
    prepared = _prepare(entry_id, mode=mode, files=files)
    check_upload_size(sum(picture.size for picture in prepared))
    # From choosing the folder until the rows are committed: were the folder changed between, the
    # only copy of a picture would stay behind in the old one. Callers open no transaction.
    with sync.using_folder():
        rows = _seal_pictures(
            entry_id, prepared, caption=cleaned_caption, now=now or vault.clock.now()
        )
        with transaction.atomic():
            vault_reads.get_entry(entry_id, mode=mode)
            rows[0].is_primary = selectors.main_image(entry_id, mode=mode) is None
            for row, picture in zip(rows, prepared, strict=True):
                try:
                    with transaction.atomic():
                        vault.insert_record(row)
                except IntegrityError:
                    if selectors.has_picture(entry_id, row.sha256, mode=mode):
                        raise errors.DuplicatePicture(picture.file.name or "") from None
                    if selectors.has_trashed_picture(entry_id, row.sha256, mode=mode):
                        raise errors.PictureInTrash(picture.file.name or "") from None
                    raise
    return rows


@transaction.atomic
def update_media(media_id: UUID, *, mode: PrivacyMode, changes: Mapping[str, object]) -> Media:
    row = selectors.get_media(media_id, mode=mode)
    if set(changes) - MEDIA_FIELDS:
        raise errors.InvalidMediaValue
    fields: list[str] = []
    turning_primary = False
    if "is_primary" in changes:
        primary = changes["is_primary"]
        if type(primary) is not bool:
            raise errors.InvalidMediaValue
        if primary != row.is_primary:
            turning_primary = primary
            row.is_primary = primary
            fields.append("is_primary")
    if "caption" in changes:
        caption = clean_caption(changes["caption"])
        if caption != row.caption:
            row.caption = caption
            fields.append("caption")
    if not fields:
        return row
    if turning_primary:
        previous = selectors.main_image(row.entry_id, mode=mode)
        if previous is not None:
            previous.is_primary = False
            vault.save_record(previous, fields=("is_primary",))
    vault.save_record(row, fields=fields)
    return row


def set_primary(media_id: UUID, *, mode: PrivacyMode, primary: bool) -> Media:
    return update_media(media_id, mode=mode, changes={"is_primary": primary})


@transaction.atomic
def trash_media(media_id: UUID, *, mode: PrivacyMode, now: datetime | None = None) -> Media:
    row = selectors.get_media(media_id, mode=mode)
    row.deleted_at = now or vault.clock.now()
    fields: list[str] = ["deleted_at"]
    if row.is_primary:
        row.is_primary = False
        fields.append("is_primary")
    vault.save_record(row, fields=fields)
    return row


@transaction.atomic
def restore_media(media_id: UUID, *, mode: PrivacyMode) -> Media:
    row = selectors.get_trashed_media(media_id, mode=mode)
    row.deleted_at = None
    fields: list[str] = ["deleted_at"]
    if selectors.main_image(row.entry_id, mode=mode) is None:
        row.is_primary = True
        fields.append("is_primary")
    vault.save_record(row, fields=fields)
    return row


@transaction.atomic
def purge_media(media_id: UUID, *, mode: PrivacyMode) -> None:
    vault.delete_record(selectors.get_trashed_media(media_id, mode=mode))


@transaction.atomic
def empty_media_trash(*, mode: PrivacyMode, only_nsfw: bool = False) -> None:
    """Purge every trashed picture of a live entry this mode sees (or only NSFW ones)."""
    for row in selectors.trashed_media_rows(mode=mode, only_nsfw=only_nsfw):
        vault.delete_record(row)


@dataclass(frozen=True)
class Picture:
    data: bytes
    content_type: str


@sensitive_variables()
def _open_picture(row: Media, *, small: bool) -> bytes:
    """From the copy here, else from the sync folder, whose answer is then the owner's."""
    here = copies.read_here(row, small=small)
    if here is not None:
        try:
            return copies.open_checked(row, here, small=small)
        except (errors.MediaCannotOpen, sync.SyncError) as error:
            logger.info("copy of image %s did not open (%s)", row.pk, type(error).__name__)
    folder = adapters.media_folder()
    try:
        sealed = folder.read(copies.path_of(row, small=small))
    except FileNotFoundError:
        raise errors.MediaFileMissing from None
    except OSError:
        raise errors.MediaCannotOpen from None
    data = copies.open_checked(row, sealed, small=small)
    copies.keep(row, sealed, small=small)
    return data


@sensitive_variables()
def _read_picture(row: Media, *, small: bool) -> Picture:
    sync.require_turned_on()  # `NotSetUp` first, also for a picture kept here
    data = _open_picture(row, small=small)
    try:
        content_type = ContentType.WEBP if small else ContentType(row.content_type)
    except ValueError:
        raise errors.MediaCannotOpen from None
    return Picture(data, content_type)


def read_picture(media_id: UUID, *, mode: PrivacyMode, small: bool) -> Picture:
    lookup = selectors.get_small_media if small else selectors.get_media
    row = lookup(media_id, mode=mode)
    try:
        return _read_picture(row, small=small)
    finally:  # reading may take long: a picture hidden meanwhile is not found, nor its error told
        lookup(media_id, mode=mode)


def picture_problem(media: Media) -> str | None:
    try:
        _read_picture(media, small=True)
    except (
        errors.MediaFileMissing,
        errors.MediaCannotOpen,
        sync.NotSetUp,
        sync.NoSyncFolder,
        sync.SyncFolderFailed,
        sync.KeyStoreUnreadable,
    ) as error:
        return error.public_message
    return None
