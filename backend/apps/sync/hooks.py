"""What a module does after each automatic sync, its lines on the sync page, which of its fields
hold money, say something only together, have words of their own or name records. `sync` may not
import the modules, so they register here (Pattern: Registry, as `vault.delete_guards`)."""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.hooks")


class AfterSync(Protocol):
    def __call__(self) -> None: ...


class Notes(Protocol):
    def __call__(self, *, mode: PrivacyMode) -> list[str]: ...


class RecordNames(Protocol):
    def __call__(self, ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, str]: ...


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


_groups: dict[str, tuple[str, ...]] = {}  # by each of its fields


def register_together(*groups: tuple[str, ...]) -> None:
    """Fields the owner chooses as one, each as "<model label>.<attname>": a year with another
    machine's month would be a birthday nobody typed. A field is in one group at most."""
    for group in groups:
        for field in group:
            if field in _groups:
                raise ValueError(f"{field} is in a group already")
        _groups.update(dict.fromkeys(group, group))


def group_of(field: str) -> tuple[str, ...] | None:
    return _groups.get(field)


# Pattern: Registry — display names for synced records without a name column.
_names: dict[str, RecordNames] = {}


def register_names(label: str, names: RecordNames) -> None:
    """Register a mode-aware name formatter for a synced record kind without a name field."""
    _names[label] = names


def names_for(label: str) -> RecordNames | None:
    return _names.get(label)


class RecordName(Protocol):
    def __call__(self, kind: str, record_id: UUID, /) -> str: ...


class FieldWords(Protocol):
    def __call__(self, value: object, /, *, name_of: RecordName) -> str: ...


class NamedRecords(Protocol):
    def __call__(self, value: object, /) -> Mapping[str, Collection[UUID]]: ...


# Pattern: Registry — a field whose stored value says nothing to the owner.
_words: dict[tuple[str, str], FieldWords] = {}


def register_words(label: str, field: str, words: FieldWords) -> None:
    """How the pages that show a record say this field of a model. The value may come from a newer
    app or an old backup: the words must take any. A record it names is called what `name_of`
    says, which knows what the page may show and what is gone."""
    _words[label, field] = words


def words_for(label: str, field: str) -> FieldWords | None:
    return _words.get((label, field))


@dataclass(frozen=True)
class NamingField:
    records: NamedRecords
    when_lost: str


# Pattern: Registry — the fields of a model that name other records without a foreign key.
_naming: dict[str, dict[str, NamingField]] = {}


def register_named(label: str, field: str, named: NamedRecords, *, when_lost: str) -> None:
    """The records this field of a model names, by kind: they count as links of its record where
    versions are compared, never where a received record is applied. It must take any value too.
    `when_lost`: what taking an old value back does once such a record is gone, for the field
    keeps its id, where a link is emptied."""
    _naming.setdefault(label, {})[field] = NamingField(named, when_lost)


def naming_fields(label: str) -> Mapping[str, NamingField]:
    return _naming.get(label, {})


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
