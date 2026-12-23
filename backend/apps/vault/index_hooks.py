"""Pattern: Registry + Observer — derived indexes follow vault writes."""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class IndexedEntry:
    id: UUID
    kind: str
    live: bool
    nsfw: bool
    title: str
    other_names: tuple[str, ...]
    tags: tuple[str, ...]


type Hook = Callable[[IndexedEntry], None]
_hooks: list[Hook] = []


def register(hook: Hook) -> None:
    if hook not in _hooks:
        _hooks.append(hook)


def hooks() -> tuple[Hook, ...]:
    return tuple(_hooks)
