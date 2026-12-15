"""Read-only access to files under the configured vault root."""

import os
import sys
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


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _final_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    _final_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    _final_path.restype = wintypes.DWORD

    def _windows_host_path(path: str) -> str:
        if path.startswith("\\\\?\\UNC\\"):
            return "\\\\" + path[8:]
        return path.removeprefix("\\\\?\\")

    def _read_windows(file: Path, expected: Path) -> bytes:
        with file.open("rb") as stream:
            # Check the handle used for the read. A separate path check can become stale.
            fd = stream.fileno()
            handle = msvcrt.get_osfhandle(fd)
            buffer = ctypes.create_unicode_buffer(512)
            length = _final_path(handle, buffer, len(buffer), 0)
            if length >= len(buffer):
                buffer = ctypes.create_unicode_buffer(length)
                length = _final_path(handle, buffer, len(buffer), 0)
            if (
                not 0 < length < len(buffer)
                # WindowsPath equality folds case even in case-sensitive NTFS directories.
                or _windows_host_path(buffer.value) != _windows_host_path(str(expected))
                or not S_ISREG(os.fstat(fd).st_mode)
            ):
                raise OSError
            return stream.read(MAX_PAGE_BYTES + 1)

else:

    def _read_posix(root: Path, parts: tuple[str, ...]) -> bytes:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
        parent = os.open(root.anchor, flags)
        try:
            for part in (*root.parts[1:], *parts[:-1]):
                child = os.open(part, flags, dir_fd=parent)
                os.close(parent)
                parent = child
            file = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(file, "rb") as stream:
                if not S_ISREG(os.fstat(file).st_mode):
                    raise OSError
                return stream.read(MAX_PAGE_BYTES + 1)
        finally:
            os.close(parent)


# Pattern: Adapter — the filesystem is used only through a read-only folder.
class LocalFolder:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._paths: dict[str, Path] = {}
        self._expected_root = root

    def walk(self) -> Iterator[FileInfo]:
        self._paths.clear()
        # Capture on-disk spelling and reject a redirected root with a different identity.
        original = self.root.stat(follow_symlinks=False)
        self._expected_root = self.root.resolve(strict=True)
        if is_link(self.root) or not os.path.samestat(
            original, self._expected_root.stat(follow_symlinks=False)
        ):
            raise OSError("The vault root changed during the scan")
        for directory, subdirs, names in os.walk(
            self._expected_root, onerror=_raise_walk_error, followlinks=False
        ):
            base = Path(directory)
            # Abort an incomplete scan if a directory changed after being queued by walk.
            if is_link(base) or base.resolve(strict=True).parts != base.parts:
                raise OSError("A vault directory changed during the scan")
            subdirs[:] = sorted(
                name for name in subdirs if name.casefold() != ".git" and not is_link(base / name)
            )
            for name in sorted(names):
                path = base / name
                if is_link(path):
                    continue
                relative = normalize("NFC", path.relative_to(self._expected_root).as_posix())
                if relative in self._paths:
                    raise OSError("Multiple paths normalize to the same vault path")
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
        parts = file.relative_to(self._expected_root).parts
        if sys.platform != "win32":
            return _read_posix(self._expected_root, parts)
        # Recheck the listed path in case Obsidian or another process moved it.
        current = file
        while current != self._expected_root:
            if is_link(current):
                raise OSError
            current = current.parent
        if is_link(self._expected_root) or not S_ISREG(file.stat(follow_symlinks=False).st_mode):
            raise OSError
        return _read_windows(file, self._expected_root.joinpath(*parts))
