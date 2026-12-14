"""Publish a complete file without replacing an existing one."""

import os
from pathlib import Path
from uuid import uuid4


def write_new_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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
