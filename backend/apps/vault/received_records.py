"""Check whether a worked-out first `rev` must be refused for a record (Pattern: Registry).

`vault` may not import `sync`, so `sync` registers its check in `SyncConfig.ready()` against
`AppliedChange`, `Conflict`, and whether this machine was ever restored from a backup
(`Machine.fresh_from > 0`). `vault.services.insert_record` asks here before using a worked-out
`rev`, so a record made again on a machine that received it before — or that forgot its
earlier writes and received changes through a restore — never reuses a version the other
machine has already passed.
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
