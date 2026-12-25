"""What a module does after each automatic sync, its lines on the sync page, and which of its
fields hold money. `sync` may not import the modules, so they register here (Pattern: Registry,
as `vault.delete_guards`)."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.hooks")


class AfterSync(Protocol):
    def __call__(self) -> None: ...


class Notes(Protocol):
    def __call__(self, *, mode: PrivacyMode) -> list[str]: ...


@dataclass(frozen=True)
class _Hooks:
    after_sync: AfterSync
    notes: Notes


_hooks: dict[str, _Hooks] = {}


def register(name: str, *, after_sync: AfterSync, notes: Notes) -> None:
    _hooks[name] = _Hooks(after_sync=after_sync, notes=notes)


_amounts: dict[tuple[str, str], tuple[str, ...]] = {}


def register_amounts(paths: Mapping[tuple[str, str], tuple[str, ...]]) -> None:
    """The fields that hold money, as (model label, field), each with the link fields that lead
    from its row to the currency: the pages that show a record write them as amounts."""
    _amounts.update(paths)


def path_to_currency(label: str, field: str) -> tuple[str, ...] | None:
    """None when the field holds no money."""
    return _amounts.get((label, field))


@contextmanager
def _guarded(name: str, when: str) -> Iterator[None]:
    """A failing hook stops neither the next one nor `sync`, whose work is worth more."""
    try:
        yield
    except Exception as error:
        # The original message may hold local paths or private data.
        logger.error("%s failed %s (%s)", name, when, type(error).__name__)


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
