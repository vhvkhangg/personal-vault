"""Check whether this machine ever received a change of a record (Pattern: Registry).

`vault` may not import `sync`, so `sync` registers its check against `AppliedChange` and
`Conflict` in `SyncConfig.ready()`. `vault.services.insert_record` asks here before using a
worked-out `rev`, so a record made again on a machine that only received it before never
reuses a version the other machine already knows.
"""

from collections.abc import Callable
from uuid import UUID

type ReceivedCheck = Callable[[str, UUID], bool]
_checks: list[ReceivedCheck] = []


def register(check: ReceivedCheck) -> None:
    if check not in _checks:  # AppConfig.ready() can run twice
        _checks.append(check)


def was_received(entity: str, entity_id: UUID) -> bool:
    return any(check(entity, entity_id) for check in _checks)
