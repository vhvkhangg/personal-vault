"""Fakes for the sync adapters: tests never touch the real Credential Manager. And their keys."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from apps.sync import keys as sync_keys


def wait_until(is_so: Callable[[], bool], *, seconds: float = 30) -> None:
    """Wait for another thread or process; fails when it takes too long."""
    deadline = time.monotonic() + seconds
    while not is_so():
        assert time.monotonic() < deadline, "waited too long"
        time.sleep(0.01)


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


class FakeProcessEnd:
    """A `ProcessEnd` that only notes what it was asked: a real one would end the test run."""

    def __init__(self) -> None:
        self.codes: list[int] = []
        self.after = 0.0
        self.ended = threading.Event()

    def end(self, code: int, *, after: float) -> None:
        self.codes.append(code)
        self.after = after
        self.ended.set()


@cache
def key_at(minute: int) -> str:
    """The sync key made at 08:`minute` UTC on 22/12/2026: real, and another one in each process,
    so it never goes into a `parametrize` value or id."""
    return sync_keys.make_key(datetime(2026, 12, 22, 8, minute, tzinfo=UTC))
