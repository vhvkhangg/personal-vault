"""The sync folder this computer keeps for itself: one line in the data dir, never in the
database, so a restored database cannot bring the other machine's path
(docs/modules/sync.md → The folder is kept by the app).

Standard library only, and plain enough for Python 3.12: `config.env` reads it at start,
and the `guard_paths` hook reads it through `config.env`. An error's own text may hold the
path: callers turn an `OSError` into a fixed message.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from uuid import uuid4

SYNC_FOLDER_FILENAME = "sync-folder.txt"
_DRIVE = re.compile(r"[A-Za-z]:")
_LONG_PATH_PREFIX = re.compile(r"^\\\\[?.]\\(?=[A-Za-z]:)")


def parse_full_path(text: str) -> Path | None:
    """`text` as a path when it is a full one on a drive letter, without control characters,
    else None. Network shares are refused: a share of this computer may lie in the vault or
    the data dir without its path saying so. `\\\\?\\C:\\...` is no path the owner would write."""
    if any(unicodedata.category(char) == "Cc" for char in text):
        return None
    path = Path(text)
    return path if path.is_absolute() and _DRIVE.fullmatch(path.drive) else None


def read_sync_folder(data_dir: Path) -> Path | None:
    """The kept folder; None when none was chosen or the line is not a full path. A file that
    cannot be read raises `OSError`: never the same as "not chosen"."""
    try:
        # utf-8-sig: Notepad may save a BOM.
        text = (data_dir / SYNC_FOLDER_FILENAME).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        return None
    return parse_full_path(text.strip())


def write_sync_folder(data_dir: Path, folder: Path) -> None:
    """Keep `folder`, replacing the whole file at once: a stop half-way leaves the old one."""
    temporary = data_dir / f".{SYNC_FOLDER_FILENAME}.{uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as file:
            file.write(f"{folder}\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(data_dir / SYNC_FOLDER_FILENAME)
    finally:
        temporary.unlink(missing_ok=True)


def _without_prefix(path: Path) -> Path:
    r"""`\\?\C:\a` names the same folder as `C:\a`."""
    return Path(_LONG_PATH_PREFIX.sub("", str(path)))


def _parts(path: Path) -> tuple[str, ...]:
    plain = _without_prefix(path)  # before too: ".." is not taken out behind a prefix
    try:
        full = _without_prefix(plain.resolve(strict=False))
    except OSError:
        # A failing disk: compare the text, with ".." taken out (`Path.absolute` keeps it).
        full = Path(os.path.abspath(plain))  # noqa: PTH100 - no pathlib call does that
    # Not `casefold`: it would make "Straße" and "Strasse" one folder, and Windows does not.
    return tuple(part.lower() for part in full.parts)


def same_folder(a: Path, b: Path) -> bool:
    """Whether both name one folder (resolved, case ignored)."""
    return _parts(a) == _parts(b)


def is_same_or_inside(path: Path, directory: Path) -> bool:
    outer = _parts(directory)
    return _parts(path)[: len(outer)] == outer


def folders_overlap(a: Path, b: Path) -> bool:
    """Whether the folders are the same or one holds the other."""
    return is_same_or_inside(a, b) or is_same_or_inside(b, a)
