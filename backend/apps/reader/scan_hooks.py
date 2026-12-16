"""Registry for consumers of a committed Reader scan's source texts."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class ScannedText:
    page_id: UUID
    title: str
    text: str | None


type Hook = Callable[[str, Sequence[ScannedText]], None]
_hooks: list[Hook] = []


def register(hook: Hook) -> None:
    # Pattern: Registry. Repeated AppConfig.ready calls must not duplicate a hook.
    if hook not in _hooks:
        _hooks.append(hook)


def hooks() -> tuple[Hook, ...]:
    return tuple(_hooks)
