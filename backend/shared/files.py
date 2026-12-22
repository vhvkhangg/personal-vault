"""Publish a complete file without replacing an existing one."""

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
