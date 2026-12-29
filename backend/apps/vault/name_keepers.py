"""Whether an entry keeps its old main name as another name when it is renamed (Pattern:
Registry).

A module registers a keeper for its entry kind. `services.rename_entry` asks it with the
entry and the old name, normalised; without a keeper the old name goes.
"""

from collections.abc import Callable
from uuid import UUID

type Keeper = Callable[[UUID, str], bool]
_keepers: dict[str, Keeper] = {}


def register(kind: str, keeper: Keeper) -> None:
    _keepers[kind] = keeper


def keeps(kind: str, entry_id: UUID, normalized: str) -> bool:
    keeper = _keepers.get(kind)
    return keeper is not None and keeper(entry_id, normalized)
