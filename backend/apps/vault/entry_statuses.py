"""Which kinds of entry have a status, and how to find those with one (Pattern: Registry).

A module registers its kind in `AppConfig.ready()`. What it answers is not filtered by the
privacy mode: only `selectors.entries_that_fit` asks, which filters the entries itself.
"""

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any

from django.db.models import Q, QuerySet

type Read = Callable[[Collection[str]], QuerySet[Any, Any]]


@dataclass(frozen=True)
class _KindStatuses:
    choices: tuple[tuple[str, str], ...]  # value, label
    ids: Read  # the ids of the entries with one of these statuses


_kinds: dict[str, _KindStatuses] = {}


def register(kind: str, choices: Iterable[tuple[str, str]], ids: Read) -> None:
    _kinds[kind] = _KindStatuses(tuple(choices), ids)


def choices() -> dict[str, str]:
    """Every status once (a story and a film share theirs), value → label."""
    return {value: label for one in _kinds.values() for value, label in one.choices}


def has_one_of(statuses: Collection[str]) -> Q:
    """The condition on an entry; a kind without a status never fits."""
    found = Q(pk__in=[])
    for one in _kinds.values():
        found |= Q(pk__in=one.ids(statuses))
    return found
