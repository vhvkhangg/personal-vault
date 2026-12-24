"""What a module does before each backup, before a restored copy is installed and after each
automatic sync, its lines on the sync page, and which of its fields hold money. `sync` may not
import the modules, so they register here (Pattern: Registry, as `vault.delete_guards`)."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from apps.sync.errors import MachineBusy
from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.hooks")


class BeforeBackup(Protocol):
    def __call__(self, *, now: datetime) -> None: ...


class BeforeInstall(Protocol):
    """Runs in the restored copy, caught up. `old` is the database it replaces, read-only and
    not through Django: any part of it may be damaged, or older than a table."""

    def __call__(self, *, old: sqlite3.Connection, now: datetime) -> None: ...


class AfterSync(Protocol):
    def __call__(self) -> None: ...


class Notes(Protocol):
    def __call__(self, *, mode: PrivacyMode) -> list[str]: ...


@dataclass(frozen=True)
class _Hooks:
    before_backup: BeforeBackup
    before_install: BeforeInstall
    after_sync: AfterSync
    notes: Notes


_hooks: dict[str, _Hooks] = {}


def register(
    name: str,
    *,
    before_backup: BeforeBackup,
    before_install: BeforeInstall,
    after_sync: AfterSync,
    notes: Notes,
) -> None:
    _hooks[name] = _Hooks(
        before_backup=before_backup,
        before_install=before_install,
        after_sync=after_sync,
        notes=notes,
    )


_amounts: dict[tuple[str, str], tuple[str, ...]] = {}


def register_amounts(paths: Mapping[tuple[str, str], tuple[str, ...]]) -> None:
    """The fields that hold money, as (model label, field), each with the link fields that lead
    from its row to the currency: the pages that show a record write them as amounts."""
    _amounts.update(paths)


def path_to_currency(label: str, field: str) -> tuple[str, ...] | None:
    """None when the field holds no money."""
    return _amounts.get((label, field))


@contextmanager
def _guarded(name: str, when: str, *, lets_out: tuple[type[Exception], ...] = ()) -> Iterator[None]:
    """A failing hook stops neither the next one nor `sync`, whose work is worth more; only an
    error in `lets_out` does."""
    try:
        yield
    except lets_out:
        raise
    except Exception as error:
        # The original message may hold local paths or private data.
        logger.error("%s failed %s (%s)", name, when, type(error).__name__)


def run_before_backup(*, now: datetime) -> None:
    for name, hook in _hooks.items():
        with _guarded(name, "before a backup"):
            hook.before_backup(now=now)


def run_before_install(*, old: sqlite3.Connection, now: datetime) -> None:
    """`MachineBusy` surfaces: nothing is installed yet, and going on would leave out something
    good that only the old database has."""
    for name, hook in _hooks.items():
        with _guarded(name, "before a restore", lets_out=(MachineBusy,)):
            hook.before_install(old=old, now=now)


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
