"""What a module does before each backup and after each automatic sync, and its lines on the
sync page. `sync` may not import the modules, so they register here (Pattern: Registry, as
`vault.delete_guards`)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.hooks")


class BeforeBackup(Protocol):
    def __call__(self, *, now: datetime) -> None: ...


class AfterSync(Protocol):
    def __call__(self) -> None: ...


class Notes(Protocol):
    def __call__(self, *, mode: PrivacyMode) -> list[str]: ...


@dataclass(frozen=True)
class _Hooks:
    before_backup: BeforeBackup
    after_sync: AfterSync
    notes: Notes


_hooks: dict[str, _Hooks] = {}


def register(
    name: str, *, before_backup: BeforeBackup, after_sync: AfterSync, notes: Notes
) -> None:
    _hooks[name] = _Hooks(before_backup=before_backup, after_sync=after_sync, notes=notes)


@contextmanager
def _guarded(name: str, when: str) -> Iterator[None]:
    """A failing hook stops neither the next one nor `sync`, whose work is worth more."""
    try:
        yield
    except Exception as error:
        # The original message may hold local paths or private data.
        logger.error("%s failed %s (%s)", name, when, type(error).__name__)


def run_before_backup(*, now: datetime) -> None:
    for name, hook in _hooks.items():
        with _guarded(name, "before a backup"):
            hook.before_backup(now=now)


def run_after_sync() -> None:
    """The timer only: a hook may take minutes."""
    for name, hook in _hooks.items():
        with _guarded(name, "after a sync"):
            hook.after_sync()


def page_notes(*, mode: PrivacyMode) -> list[str]:
    lines: list[str] = []
    for name, hook in _hooks.items():
        with _guarded(name, "on the sync page"):
            lines += hook.notes(mode=mode)
    return lines
