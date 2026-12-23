"""Pattern: Adapter — access to the shared folder, the copies kept here, age and Pillow."""

from __future__ import annotations

import logging
import shutil
import sqlite3
import stat
import time
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC
from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import Protocol
from uuid import UUID

from django.conf import settings
from django.views.decorators.debug import sensitive_variables
from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError
from pyrage import (  # type: ignore[import-untyped]
    DecryptError,
    IdentityError,
    decrypt,
    encrypt,
    x25519,
)

from apps.media.errors import DamagedPicture, MediaCannotOpen, NotAPicture, TooManyPixels
from apps.media.models import ContentType, Media
from apps.sync.services import base_dir
from shared.files import replace_file, write_new_file

logger = logging.getLogger("media.adapters")

OPEN_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
CONTENT_TYPES = {
    "JPEG": ContentType.JPEG,
    "MPO": ContentType.JPEG,  # Pillow's JPEG loader uses MPO for multi-frame JPEGs.
    "PNG": ContentType.PNG,
    "WEBP": ContentType.WEBP,
    "GIF": ContentType.GIF,
}
MAX_PIXELS = 64_000_000


class MediaFolder:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self, rel: str) -> bytes:
        return (self.path / rel).read_bytes()

    def exists(self, rel: str) -> bool:
        return (self.path / rel).is_file()

    def names(self, rel: str) -> list[str]:
        """Everything in the folder `rel`, by name; nothing when there is no such folder."""
        try:
            return sorted(entry.name for entry in (self.path / rel).iterdir())
        except FileNotFoundError:
            return []

    def file_size(self, rel: str) -> int | None:
        """In bytes; None when `rel` is not a file."""
        info = (self.path / rel).stat()
        return info.st_size if stat.S_ISREG(info.st_mode) else None

    def write_new(self, rel: str, data: bytes) -> None:
        base_dir()  # raises when the sync folder went meanwhile: it is never made again here
        write_new_file(self.path / rel, data, base=self.path.parent)


def media_folder() -> MediaFolder:
    """`PV-Media` in the sync folder, or sync's own error when there is none or it is gone."""
    return MediaFolder(base_dir() / "PV-Media")


def original_path(media: Media) -> str:
    return f"{media.created_at.astimezone(UTC):%Y-%m}/{media.pk}.age"


def small_path(media: Media) -> str:
    return f"{media.created_at.astimezone(UTC):%Y-%m}/{media.pk}.small.age"


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def monotonic() -> float:
    return time.monotonic()


# Keeping pictures never leaves less than this for the database.
MIN_FREE = 5 * 1024**3
LARGEST_SEALED = 31 * 1024**2  # an original of 30 MB and what age adds
_keeping = Lock()  # one writer at a time, for the room and for `replace_file`


class LocalPictures:
    """This machine's own copies: the names and the sealed bytes of `PV-Media`."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self, rel: str) -> bytes:
        return (self.path / rel).read_bytes()

    def names(self) -> set[str]:
        """Every kept file as `2026-12/<file>`; none when there is no folder yet."""
        try:
            months = [entry for entry in self.path.iterdir() if entry.is_dir()]
        except FileNotFoundError:
            return set()
        return {f"{month.name}/{file.name}" for month in months for file in month.iterdir()}

    def keep(self, rel: str, data: bytes) -> None:
        """Nothing without room, which is checked with the write, one writer at a time: two
        writers that both saw the last room would together take too much."""
        with _keeping:
            if self.has_room():
                replace_file(self.path / rel, data)

    def has_room(self) -> bool:
        return free_bytes(self.path.parent) >= MIN_FREE + LARGEST_SEALED


def local_pictures() -> LocalPictures:
    return LocalPictures(Path(settings.DATA_DIR) / "media")


class KeyCipher(Protocol):
    def new_identity(self) -> str: ...
    def is_identity(self, text: str) -> bool: ...
    def encrypt(self, data: bytes, *, identity: str) -> bytes: ...
    def decrypt(self, data: bytes, *, identity: str) -> bytes: ...


class X25519Cipher:
    def new_identity(self) -> str:
        return str(x25519.Identity.generate())

    @sensitive_variables()
    def is_identity(self, text: str) -> bool:
        try:
            x25519.Identity.from_str(text)
        except IdentityError:
            return False
        return True

    @sensitive_variables()
    def encrypt(self, data: bytes, *, identity: str) -> bytes:
        recipient = x25519.Identity.from_str(identity).to_public()
        sealed: bytes = encrypt(data, [recipient])
        return sealed

    @sensitive_variables()
    def decrypt(self, data: bytes, *, identity: str) -> bytes:
        try:
            opened: bytes = decrypt(data, [x25519.Identity.from_str(identity)])
        except DecryptError, ValueError, TypeError:
            raise MediaCannotOpen from None
        return opened


key_cipher: KeyCipher = X25519Cipher()


def old_keys(db: sqlite3.Connection) -> Iterator[tuple[UUID, bytes | None]]:
    """The image keys kept in a database file that Django does not open, None for one that is
    named there but cannot be read. A damaged index must not hide what the table has, nor the
    other way round, so both are asked, the table first. The bytes may still be damaged."""
    query = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'media_mediakey'"
    try:
        has_table = db.execute(query).fetchone() is not None
    except sqlite3.DatabaseError as error:
        # No database at all, which is often why the owner restores: the command says so itself.
        logger.debug("no image keys in the old database (%s)", type(error).__name__)
        return
    if not has_table:
        return  # older than the table
    names = {
        name
        for (name,) in (
            *_readable_rows(db, "SELECT key FROM media_mediakey ORDER BY key"),  # the index
            *_readable_rows(db, "SELECT key FROM media_mediakey NOT INDEXED"),
        )
    }
    for name in names:
        try:
            key_id = UUID(str(name))
        except ValueError:
            logger.warning("an old image key has a damaged id")
            continue
        rows = _readable_rows(
            db, "SELECT key, sealed FROM media_mediakey NOT INDEXED WHERE key = ?", name
        ) or _rows_by_index(db, name)
        sealed = rows[0][1] if rows else None
        yield key_id, sealed if isinstance(sealed, bytes) else None


def _rows_by_index(db: sqlite3.Connection, name: object) -> list[tuple[object, ...]]:
    """Past a damaged page, where a scan of the table ends. The id is read again from the row
    itself: a damaged index can point at the row of another key."""
    return [
        row
        for (rowid,) in _readable_rows(db, "SELECT rowid FROM media_mediakey WHERE key = ?", name)
        for row in _readable_rows(
            db, "SELECT key, sealed FROM media_mediakey NOT INDEXED WHERE rowid = ?", rowid
        )
        if row[0] == name
    ]


def _readable_rows(db: sqlite3.Connection, query: str, *values: object) -> list[tuple[object, ...]]:
    """The rows up to the first page that cannot be read."""
    rows: list[tuple[object, ...]] = []
    try:
        for row in db.execute(query, values):
            rows.append(row)
    except sqlite3.Error as error:
        logger.warning("old image keys not all readable (%s)", type(error).__name__)
    return rows


@dataclass(frozen=True)
class PictureFacts:
    content_type: ContentType
    width: int
    height: int


def _check_pixels(image: Image.Image) -> None:
    if image.width * image.height > MAX_PIXELS:
        raise TooManyPixels("")


@sensitive_variables()
def inspect(data: bytes) -> PictureFacts:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=OPEN_FORMATS) as image:
                _check_pixels(image)
                facts = PictureFacts(CONTENT_TYPES[image.format or ""], image.width, image.height)
                image.verify()
            with Image.open(BytesIO(data), formats=OPEN_FORMATS) as image:
                for frame in ImageSequence.Iterator(image):
                    _check_pixels(frame)
                    frame.load()
    except UnidentifiedImageError:
        raise NotAPicture("") from None
    except Image.DecompressionBombWarning, Image.DecompressionBombError:
        raise TooManyPixels("") from None
    except OSError, SyntaxError, ValueError:
        raise DamagedPicture("") from None
    return facts


@sensitive_variables()
def small_picture(data: bytes) -> bytes:
    try:
        with (
            Image.open(BytesIO(data), formats=OPEN_FORMATS) as image,
            ImageOps.exif_transpose(image) as upright,
        ):
            mode = "RGBA" if upright.has_transparency_data else "RGB"
            with upright.convert(mode) as small:
                small.thumbnail((480, 480))
                result = BytesIO()
                small.save(result, format="WEBP", quality=80)
                return result.getvalue()
    except OSError, SyntaxError, ValueError:
        raise DamagedPicture("") from None
