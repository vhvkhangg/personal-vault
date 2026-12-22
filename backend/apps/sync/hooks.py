"""What a module does before each backup, and its line on the sync page. `sync` may not import
the modules, so they register here (Pattern: Registry, as `vault.hide_guards`)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.hooks")


class BeforeBackup(Protocol):
    def __call__(self, *, now: datetime) -> None: ...


class Note(Protocol):
    def __call__(self, *, mode: PrivacyMode) -> str | None: ...


@dataclass(frozen=True)
class _Hooks:
    before_backup: BeforeBackup
    note: Note


_hooks: dict[str, _Hooks] = {}


def register(name: str, *, before_backup: BeforeBackup, note: Note) -> None:
    _hooks[name] = _Hooks(before_backup=before_backup, note=note)


def run_before_backup(*, now: datetime) -> None:
    """Run every hook. A failing one never stops the backup, which is worth more."""
    for name, hook in _hooks.items():
        try:
            hook.before_backup(now=now)
        except Exception as error:
            # The original message may hold local paths or private data.
            logger.error("%s failed before a backup (%s)", name, type(error).__name__)


def page_notes(*, mode: PrivacyMode) -> list[str]:
    notes = (hook.note(mode=mode) for hook in _hooks.values())
    return [note for note in notes if note is not None]
