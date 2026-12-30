"""Write a complete file: a new one, or the replacement of an old one."""

import os
from pathlib import Path
from uuid import uuid4


def write_new_file(path: Path, data: bytes, *, base: Path) -> None:
    """Write `path`, making only the folders below `base`. A missing `base` (a Drive folder
    that went a moment ago) is `FileNotFoundError`: it is never made again here."""
    if not path.is_relative_to(base):
        raise ValueError("The file must lie below its base folder.")
    folder = base
    for part in path.parent.relative_to(base).parts:
        folder /= part
        folder.mkdir(exist_ok=True)  # one level: a missing parent raises
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    file = temporary.open("xb")
    try:
        with file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if os.name == "nt":
            temporary.rename(path)  # Windows atomically refuses an existing target.
        else:
            path.hardlink_to(temporary)  # POSIX rename would replace the target.
    finally:
        temporary.unlink(missing_ok=True)


def replace_file(path: Path, data: bytes) -> None:
    """`overwrite_file`, making the folders of `path` first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    overwrite_file(path, data)


def overwrite_file(path: Path, data: bytes) -> None:
    """Write `path` whole, over an old one, in a folder that is there (`FileNotFoundError` when
    it went). The temporary name is always the same: the next try overwrites what a killed app
    left, so nothing piles up. The caller lets one writer in at a time."""
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        with temporary.open("wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
