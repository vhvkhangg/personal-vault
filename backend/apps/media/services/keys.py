"""The image keys: this machine's own one, the copies kept in the database, and what was
opened in this process (docs/modules/media.md → S6a).

One key id may have two sealed copies, the file in `PV-Media/keys` and the kept `MediaKey`.
They are the same bytes unless one was damaged or replaced; neither is ever overwritten."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Lock
from uuid import UUID

from django.db import DatabaseError
from django.views.decorators.debug import sensitive_variables

from apps.media import adapters, errors, selectors
from apps.media.models import MediaKey
from apps.sync import services as sync
from apps.vault import services as vault
from shared.privacy import PrivacyMode

logger = logging.getLogger("media.keys")
KEYS_FOLDER = "keys"
MAX_KEY_FILE_SIZE = 10 * 1024
KEY_OPEN_RETRY = timedelta(seconds=60)
# A sealed copy of a key: its key id and the SHA-256 of its bytes.
type _Copy = tuple[UUID, str]
_identities: dict[_Copy, str] = {}
_retry_key_after: dict[tuple[_Copy, PrivacyMode], datetime] = {}
_identity_lock = Lock()


def key_path(key_id: UUID) -> str:
    return f"{KEYS_FOLDER}/{key_id}.age"


def _kept(key_id: UUID) -> bytes | None:
    row = MediaKey.objects.filter(pk=key_id).first()
    return None if row is None else bytes(row.sealed)


def _keep(key_id: UUID, sealed: bytes, *, now: datetime) -> None:
    """Never replaces a kept copy."""
    MediaKey.objects.get_or_create(key=key_id, defaults={"sealed": sealed, "kept_at": now})


@sensitive_variables()
def _unseal(sealed: bytes) -> str:
    """The image key in `sealed`. Slow: the sync key takes about 2 s."""
    try:
        identity = sync.open_secret(sealed).decode("ascii")
    except UnicodeError, sync.SecretCannotOpen:
        raise errors.MediaCannotOpen from None
    if not adapters.key_cipher.is_identity(identity):
        raise errors.MediaCannotOpen
    return identity


def _copy(key_id: UUID, sealed: bytes) -> _Copy:
    return key_id, sha256(sealed).hexdigest()


def _is_waiting(copy: _Copy, *, mode: PrivacyMode) -> bool:
    """Whether this copy failed to open in the last minute. Counted for each mode apart: a
    failed PRIVATE open never makes a PUBLIC one wait."""
    retry_at = _retry_key_after.get((copy, mode))
    return retry_at is not None and vault.clock.now() < retry_at


@sensitive_variables()
def _open_copy(key_id: UUID, sealed: bytes, *, mode: PrivacyMode) -> str | None:
    """Caller holds the identity lock. Remember an opened key and throttle failed opens."""
    copy = _copy(key_id, sealed)
    if _is_waiting(copy, mode=mode):
        return None
    if copy not in _identities:
        try:
            _identities[copy] = _unseal(sealed)
        except errors.MediaCannotOpen:
            _retry_key_after[copy, mode] = vault.clock.now() + KEY_OPEN_RETRY
            return None
    _retry_key_after.pop((copy, mode), None)
    return _identities[copy]


def _sealed_copies(key_id: UUID, *, folder: adapters.MediaFolder | None) -> Iterator[bytes]:
    """The key file, then the kept copy when it differs; `MediaFileMissing` with neither.
    Without a folder, only the kept copy."""
    in_file, is_missing = None, folder is None
    if folder is not None:
        try:
            in_file = folder.read(key_path(key_id))
        except FileNotFoundError:
            is_missing = True
        except OSError as error:  # Drive cannot read it for a moment: the kept copy may do
            logger.warning("image key %s could not be read (%s)", key_id, type(error).__name__)
    if in_file is not None:
        yield in_file
    kept = _kept(key_id)
    if kept is None and is_missing:
        raise errors.MediaFileMissing
    if kept is not None and kept != in_file:
        yield kept


@sensitive_variables()
def _decrypted(data: bytes, *, identity: str) -> bytes | None:
    try:
        return adapters.key_cipher.decrypt(data, identity=identity)
    except errors.MediaCannotOpen:
        return None


@sensitive_variables()
def open_sealed(
    data: bytes, *, key_id: UUID, folder: adapters.MediaFolder | None, mode: PrivacyMode
) -> bytes:
    """Open a picture with any copy of its key; it fails only when none opens it. The keys
    already open come first: a normal view then reads neither the file nor the database.
    Without a folder, the key file is left alone: only the kept copy is tried.

    No generator may hold an opened key: once it raises, `sensitive_variables` no longer
    covers it and an error report would show the key."""
    with _identity_lock:
        known = [
            identity
            for copy, identity in _identities.items()
            if copy[0] == key_id and not _is_waiting(copy, mode=mode)
        ]
    for identity in known:
        opened = _decrypted(data, identity=identity)
        if opened is not None:
            return opened
    for sealed in _sealed_copies(key_id, folder=folder):
        with _identity_lock:
            found = _open_copy(key_id, sealed, mode=mode)
        if found is None or found in known:
            continue
        opened = _decrypted(data, identity=found)
        if opened is not None:
            return opened
    raise errors.MediaCannotOpen


def can_open(key_id: UUID, *, folder: adapters.MediaFolder, mode: PrivacyMode) -> bool:
    """Whether any copy of the key opens now, so that its pictures are worth reading."""
    try:
        for sealed in _sealed_copies(key_id, folder=folder):
            with _identity_lock:
                if _open_copy(key_id, sealed, mode=mode) is not None:
                    return True
    except errors.MediaFileMissing:
        return False
    return False


@sensitive_variables()
def _make_key(key_id: UUID, *, folder: adapters.MediaFolder) -> None:
    """Write this machine's key and keep it, before anything is sealed with it."""
    known = (identity for copy, identity in _identities.items() if copy[0] == key_id)
    identity = next(known, None) or adapters.key_cipher.new_identity()
    sealed = sync.seal_secret(identity.encode("ascii"))
    try:
        folder.write_new(key_path(key_id), sealed)
    except FileExistsError:
        return  # another process made the key first: the one in the file is used
    _keep(key_id, sealed, now=vault.clock.now())
    _identities[_copy(key_id, sealed)] = identity


def _put_back(key_id: UUID, sealed: bytes, *, folder: adapters.MediaFolder) -> None:
    try:
        folder.write_new(key_path(key_id), sealed)
    except FileExistsError:
        logger.info("image key %s is there again", key_id)


@sensitive_variables()
def own_key(*, folder: adapters.MediaFolder, mode: PrivacyMode) -> tuple[UUID, str]:
    """The key that seals this machine's new pictures: the one in the file, else the kept one.
    A second key under the same id would leave older pictures behind, so one is made only when
    there is no file, no kept copy and no image naming it. The same in both modes: a hidden
    image names the key too, and the answer tells no more than that the file is missing."""
    key_id = sync.machine_key_id()
    with _identity_lock:
        if not folder.exists(key_path(key_id)):
            kept = _kept(key_id)
            if kept is not None:
                _put_back(key_id, kept, folder=folder)
            elif selectors.key_is_referenced(key_id, mode=PrivacyMode.PRIVATE):  # by any image
                raise errors.MediaFileMissing
            else:
                _make_key(key_id, folder=folder)
        for sealed in _sealed_copies(key_id, folder=folder):
            identity = _open_copy(key_id, sealed, mode=mode)
            if identity is not None:
                # A file can be here with no kept copy: saving it failed, or another process
                # made it. No picture may be sealed with a key that only the file holds.
                _keep(key_id, sealed, now=vault.clock.now())
                return key_id, identity
    raise errors.MediaCannotOpen


def _key_id_of(name: str) -> UUID | None:
    """The id in a key file's name, `<uuid>.age` exactly as the app writes it."""
    try:
        key_id = UUID(name.removesuffix(".age"))
    except ValueError:
        return None
    return key_id if name == f"{key_id}.age" else None


def _keep_file(key_id: UUID, *, folder: adapters.MediaFolder, now: datetime) -> None:
    size = folder.file_size(key_path(key_id))
    if size is None or size > MAX_KEY_FILE_SIZE:
        return
    sealed = folder.read(key_path(key_id))
    _unseal(sealed)  # only a file that holds an image key is kept
    _keep(key_id, sealed, now=now)


def keep_keys(*, now: datetime) -> None:
    """Keep the key files not kept yet, each machine's, and write missing files again. The
    caller holds the sync folder. One failing file never stops the others."""
    folder = adapters.media_folder()
    try:
        names = folder.names(KEYS_FOLDER)
    except OSError as error:
        logger.warning("image keys could not be listed (%s)", type(error).__name__)
        names = []
    already = set(MediaKey.objects.values_list("pk", flat=True))
    for name in names:
        key_id = _key_id_of(name)
        if key_id is None or key_id in already:
            continue
        try:
            _keep_file(key_id, folder=folder, now=now)
        except (OSError, DatabaseError, sync.SyncError, errors.MediaCannotOpen) as error:
            logger.warning("image key %s not kept (%s)", key_id, type(error).__name__)
    for row in MediaKey.objects.all():
        try:
            if not folder.exists(key_path(row.pk)):
                _put_back(row.pk, bytes(row.sealed), folder=folder)
        except (OSError, sync.SyncError) as error:
            logger.warning("image key %s not written (%s)", row.pk, type(error).__name__)


def keep_old_keys(*, old: sqlite3.Connection, now: datetime) -> None:
    """Before a restored copy is installed: add the keys that only the database it replaces
    keeps, by the rule of a key file: only one that opens. SQLite reads damaged bytes without
    an error, and once kept they would block the good copy of the file or of the other
    machine. One left out is not lost: the replaced database is set aside, never deleted.

    `MachineBusy` surfaces: the key may be good, and the restore would say it is done without it."""
    already = set(MediaKey.objects.values_list("pk", flat=True))
    for key_id, sealed in adapters.old_keys(old):
        if key_id in already:
            continue  # before it is opened, which is slow
        if sealed is None or len(sealed) > MAX_KEY_FILE_SIZE:
            logger.warning("image key %s not readable in the old database", key_id)
            continue
        try:
            _unseal(sealed)
            _keep(key_id, sealed, now=now)
        except sync.MachineBusy:
            raise
        except (OSError, DatabaseError, sync.SyncError, errors.MediaCannotOpen) as error:
            logger.warning("old image key %s not kept (%s)", key_id, type(error).__name__)
