"""Fakes for the sync adapters: tests never touch the real Credential Manager, and most
skip scrypt's deliberate slowness."""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
from typing import Any

import pytest

from apps.sync.adapters import CannotOpen


def make_unreadable(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """Make `target` fail to read, as a Drive folder or file can for a moment: listing it or
    reading its metadata raises PermissionError, and the standard library's yes/no checks
    answer False (they swallow the error)."""

    def failing(name: str) -> None:
        real = getattr(Path, name)

        def call(self: Path, *args: Any, **kwargs: Any) -> Any:
            if self == target:
                raise PermissionError("Drive could not read this")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, call)

    def answering_false(name: str) -> None:
        real = getattr(Path, name)

        def call(self: Path, *args: Any, **kwargs: Any) -> Any:
            return False if self == target else real(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, call)

    for name in ("stat", "iterdir"):
        failing(name)
    for name in ("exists", "is_dir", "is_file"):
        answering_false(name)


def files_under(root: Path) -> list[str]:
    """Every file below `root`, relative, read with `os.walk` (untouched by `make_unreadable`)."""
    return sorted(
        str(Path(folder, name).relative_to(root))
        for folder, _, names in os.walk(root)
        for name in names
    )


class FakeKeys:
    """A `KeyStore` in memory."""

    def __init__(self) -> None:
        self.stored: str | None = None

    def get(self) -> str | None:
        return self.stored

    def set(self, passphrase: str) -> None:
        self.stored = passphrase


class FakePower:
    """Deterministic `PowerStatus` fake so tests do not depend on the host machine."""

    def __init__(self, *, battery: bool = False) -> None:
        self.battery = battery

    def has_battery(self) -> bool:
        return self.battery


class FakeDriveFinder:
    """A `DriveFinder` that never looks at a real drive: it finds what the test gives it."""

    def __init__(self, *found: Path) -> None:
        self.found = list(found)

    def candidates(self) -> list[Path]:
        return list(self.found)


class FakeCipher:
    """A fast `Cipher` with age's contract (a wrong passphrase or a damaged file does not
    open) but no secrecy: the data stays readable. Tests about the file itself use the
    real cipher (the `real_cipher` fixture)."""

    HEADER = b"fake-cipher/v1\n"

    def encrypt(self, data: bytes, secret: str) -> bytes:
        return self.HEADER + self._tag(data, secret) + data

    def decrypt(self, data: bytes, secret: str) -> bytes:
        start = len(self.HEADER) + hashlib.sha256().digest_size
        body, tag = data[start:], data[len(self.HEADER) : start]
        if not data.startswith(self.HEADER) or not hmac.compare_digest(
            tag, self._tag(body, secret)
        ):
            raise CannotOpen
        return body

    @staticmethod
    def _tag(data: bytes, secret: str) -> bytes:
        return hmac.new(secret.encode("utf-8"), data, hashlib.sha256).digest()
