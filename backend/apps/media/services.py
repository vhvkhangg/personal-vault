"""Validate and seal uploads, record image changes, and open visible pictures."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from threading import Lock
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.models import ContentType, Media
from apps.sync import services as sync
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode

MAX_FILE_SIZE = 30 * 1024**2
MAX_UPLOAD_SIZE = 200 * 1024**2
MAX_UPLOAD_FILES = 10
_identities: dict[UUID, str] = {}
_identity_lock = Lock()


def original_path(media: Media) -> str:
    return f"{media.created_at.astimezone(UTC):%Y-%m}/{media.pk}.age"


def small_path(media: Media) -> str:
    return f"{media.created_at.astimezone(UTC):%Y-%m}/{media.pk}.small.age"


def key_path(key_id: UUID) -> str:
    return f"keys/{key_id}.age"


@sensitive_variables()
def _identity(key_id: UUID, *, folder: adapters.MediaFolder) -> str:
    """Caller holds the identity lock so each key is opened only once per process."""
    cached = _identities.get(key_id)
    if cached is not None:
        return cached
    try:
        identity = sync.open_secret(folder.read(key_path(key_id))).decode("ascii")
    except FileNotFoundError:
        raise errors.MediaFileMissing from None
    except OSError, UnicodeError, sync.SecretCannotOpen:
        raise errors.MediaCannotOpen from None
    _identities[key_id] = identity
    return identity


@sensitive_variables()
def _own_key(*, folder: adapters.MediaFolder) -> tuple[UUID, str]:
    key_id = sync.machine_key_id()
    with _identity_lock:
        path = key_path(key_id)
        if not folder.exists(path):
            identity = _identities.get(key_id) or adapters.key_cipher.new_identity()
            try:
                folder.write_new(path, sync.seal_secret(identity.encode("ascii")))
            except FileExistsError:
                _identities.pop(key_id, None)  # Another process created the key first.
            else:
                _identities[key_id] = identity
        return key_id, _identity(key_id, folder=folder)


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
    entry_id: UUID, prepared: Sequence[_Prepared], *, private: bool, now: datetime
) -> list[Media]:
    folder = adapters.media_folder()
    rows = []
    try:
        key, identity = _own_key(folder=folder)
        for picture in prepared:
            row = Media(
                entry_id=entry_id, is_private=private, key=key, sha256=picture.digest,
                content_type=picture.facts.content_type, size=picture.size,
                width=picture.facts.width, height=picture.facts.height, created_at=now,
            )  # fmt: skip
            data = picture.file.read()
            folder.write_new(
                original_path(row), adapters.key_cipher.encrypt(data, identity=identity)
            )
            folder.write_new(
                small_path(row), adapters.key_cipher.encrypt(picture.small, identity=identity)
            )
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
    prepared = _prepare(entry_id, mode=mode, files=files)
    check_upload_size(sum(picture.size for picture in prepared))
    rows = _seal_pictures(entry_id, prepared, private=private, now=now or vault.clock.now())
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
def _read_picture(row: Media, *, small: bool) -> Picture:
    folder = adapters.media_folder()
    sync.machine_key_id()
    try:
        sealed = folder.read(small_path(row) if small else original_path(row))
    except FileNotFoundError:
        raise errors.MediaFileMissing from None
    except OSError:
        raise errors.MediaCannotOpen from None
    try:
        content_type = ContentType.WEBP if small else ContentType(row.content_type)
    except ValueError:
        raise errors.MediaCannotOpen from None
    with _identity_lock:
        identity = _identity(row.key, folder=folder)
    data = adapters.key_cipher.decrypt(sealed, identity=identity)
    if not small and sha256(data).hexdigest() != row.sha256:
        raise errors.MediaCannotOpen
    return Picture(data, content_type)


def read_picture(media_id: UUID, *, mode: PrivacyMode, small: bool) -> Picture:
    return _read_picture(selectors.get_media(media_id, mode=mode), small=small)


def picture_problem(media: Media) -> str | None:
    try:
        _read_picture(media, small=True)
    except (
        errors.MediaFileMissing,
        errors.MediaCannotOpen,
        sync.NotSetUp,
        sync.NoSyncFolder,
    ) as error:
        return error.public_message
    return None
