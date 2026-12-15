"""Read-only access to files under the configured vault root."""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISREG
from typing import Protocol
from unicodedata import normalize

MAX_PAGE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class FileInfo:
    path: str
    size: int
    modified_at: datetime


class VaultFolder(Protocol):
    def walk(self) -> Iterator[FileInfo]: ...

    def read(self, path: str) -> bytes: ...


def _raise_walk_error(error: OSError) -> None:
    raise error


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


# Pattern: Adapter — the filesystem is used only through a read-only folder.
class LocalFolder:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._paths: dict[str, Path] = {}
        self._resolved_root = root

    def walk(self) -> Iterator[FileInfo]:
        self._paths.clear()
        self._resolved_root = self.root.resolve(strict=True)
        for directory, subdirs, names in os.walk(
            self._resolved_root, onerror=_raise_walk_error, followlinks=False
        ):
            base = Path(directory)
            subdirs[:] = sorted(
                name for name in subdirs if name.casefold() != ".git" and not _is_link(base / name)
            )
            for name in sorted(names):
                path = base / name
                if _is_link(path):
                    continue
                relative = normalize("NFC", path.relative_to(self._resolved_root).as_posix())
                if relative in self._paths:
                    continue
                try:
                    stat = path.stat(follow_symlinks=False)
                except OSError:
                    # Still report a listed file that disappeared or became unreadable.
                    size, modified = 0, datetime.fromtimestamp(0, UTC)
                else:
                    if not S_ISREG(stat.st_mode):
                        continue
                    size, modified = stat.st_size, datetime.fromtimestamp(stat.st_mtime, UTC)
                self._paths[relative] = path
                yield FileInfo(relative, size, modified)

    def read(self, path: str) -> bytes:
        file = self._paths.get(path)
        if file is None:
            raise FileNotFoundError
        # Recheck the listed path in case Obsidian or another process moved it.
        current = file
        while current != self._resolved_root:
            if _is_link(current):
                raise OSError
            current = current.parent
        with file.open("rb") as stream:
            return stream.read(MAX_PAGE_BYTES + 1)
