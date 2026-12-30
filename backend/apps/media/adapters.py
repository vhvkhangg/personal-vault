"""Pattern: Adapter — access to the shared folder, the copies kept here and Pillow."""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
import warnings
from dataclasses import dataclass
from datetime import UTC
from io import BytesIO
from pathlib import Path
from threading import Lock
from uuid import UUID

from django.conf import settings
from django.views.decorators.debug import sensitive_variables
from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

from apps.media.errors import DamagedPicture, NotAPicture, TooManyPixels
from apps.media.models import ContentType, Media
from apps.sync.services import base_dir
from shared.files import overwrite_file, replace_file, write_new_file

OPEN_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
CONTENT_TYPES = {
    "JPEG": ContentType.JPEG,
    "MPO": ContentType.JPEG,  # Pillow's JPEG loader uses MPO for multi-frame JPEGs.
    "PNG": ContentType.PNG,
    "WEBP": ContentType.WEBP,
    "GIF": ContentType.GIF,
}
MAX_PIXELS = 64_000_000
_MONTH_NAME = re.compile(r"\A[0-9]{4}-(?:0[1-9]|1[0-2])\Z")
_PICTURE_NAME = re.compile(
    r"\A[0-9]{4}-(?:0[1-9]|1[0-2])/"
    r"(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"(?:\.small)?\.age\Z"
)


def picture_id(rel: str) -> UUID | None:
    """The image id of a strict `<YYYY-MM>/<uuid>[.small].age` relative path, or None."""
    match = _PICTURE_NAME.fullmatch(rel)
    return None if match is None else UUID(match.group("id"))


@dataclass(frozen=True)
class FileStamp:
    """What a folder tells of a file without opening it. Another stamp: another content."""

    size: int
    modified_ns: int


def _picture_files(root: Path) -> dict[str, FileStamp]:
    """Every strict picture file `<YYYY-MM>/<uuid>[.small].age` below `root`; empty if missing.
    One pass over the folders (`scandir`: on Windows they hold the sizes too), no file opened."""
    found: dict[str, FileStamp] = {}
    try:
        months = os.scandir(root)
    except FileNotFoundError:
        return found
    with months:
        for month in months:
            if not _MONTH_NAME.fullmatch(month.name) or not month.is_dir(follow_symlinks=False):
                continue
            if month.is_junction():  # a link of Windows, which counts as a folder above
                continue
            with os.scandir(month.path) as children:
                for child in children:
                    rel = f"{month.name}/{child.name}"
                    if picture_id(rel) is not None and child.is_file(follow_symlinks=False):
                        status = child.stat(follow_symlinks=False)
                        found[rel] = FileStamp(status.st_size, status.st_mtime_ns)
    return found


def _has_picture(root: Path, rel: str) -> bool:
    """Whether there is a file of this strict name below `root`; a folder or a link in its place
    is refused, so that nothing outside is ever read, written or removed through it."""
    if picture_id(rel) is None:
        raise ValueError("Not a picture file name.")
    target = root / rel
    for path in (target.parent, target):
        try:
            st_mode = path.lstat().st_mode
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(st_mode) or path.is_junction():
            raise ValueError("Refusing a link in place of a picture.")
    if stat.S_ISDIR(st_mode):
        raise IsADirectoryError("Refusing a folder with the name of a picture.")
    return True


def _delete_picture(root: Path, rel: str) -> None:
    """Delete one strict picture file below `root`; missing is done, folders are never removed."""
    if _has_picture(root, rel):
        (root / rel).unlink(missing_ok=True)


class MediaFolder:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self, rel: str) -> bytes:
        return (self.path / rel).read_bytes()

    def has(self, rel: str) -> bool:
        return _has_picture(self.path, rel)

    def files(self) -> dict[str, FileStamp]:
        """Every picture file in `PV-Media` as `YYYY-MM/<uuid>[.small].age`, none opened."""
        next(self.path.parent.iterdir(), None)  # raises if the sync folder is gone or unreadable
        return _picture_files(self.path)

    def names(self) -> set[str]:
        return set(self.files())

    def write_new(self, rel: str, data: bytes) -> None:
        base_dir()  # raises when the sync folder went meanwhile: it is never made again here
        write_new_file(self.path / rel, data, base=self.path.parent)

    def replace(self, rel: str, data: bytes) -> None:
        """Write over a picture file that is there, whole. It makes no folder. Only "Kiểm tra
        ảnh" may: every other file in `PV-Media` stays as it was written."""
        base_dir()  # raises when the sync folder went meanwhile
        if not self.has(rel):
            raise FileNotFoundError("No picture file to replace.")
        overwrite_file(self.path / rel, data)

    def delete(self, rel: str) -> None:
        if picture_id(rel) is None:
            raise ValueError("Not a picture file name.")
        base_dir()  # raises when the sync folder went meanwhile
        _delete_picture(self.path, rel)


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

    def has(self, rel: str) -> bool:
        return _has_picture(self.path, rel)

    def files(self) -> dict[str, FileStamp]:
        """Every kept picture file (`YYYY-MM/<uuid>[.small].age`), none opened; empty when no
        folder yet."""
        return _picture_files(self.path)

    def names(self) -> set[str]:
        return set(self.files())

    def delete(self, rel: str) -> None:
        _delete_picture(self.path, rel)

    def keep(self, rel: str, data: bytes) -> bool:
        """Whether it was kept: nothing without room, which is checked with the write, one writer
        at a time: two writers that both saw the last room would together take too much."""
        with _keeping:
            if not self.has_room():
                return False
            replace_file(self.path / rel, data)
            return True

    def has_room(self) -> bool:
        return free_bytes(self.path.parent) >= MIN_FREE + LARGEST_SEALED


def local_pictures() -> LocalPictures:
    return LocalPictures(Path(settings.DATA_DIR) / "media")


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
