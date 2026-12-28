"""Check whether a worked-out first `rev` must be refused for a record (Pattern: Registry).

`vault` may not import `sync`, so `sync` registers two checks in `SyncConfig.ready()`:
- `was_received(entity, entity_id)`: whether an incoming change of that exact id was ever
  applied (`AppliedChange`) or held (`Conflict`) here;
- `was_restored()`: whether this machine was ever restored from a backup (`Machine.fresh_from > 0`).

`vault.services.insert_record` checks both, while `vault.services.insert_worked_out` (used
only for `BankMail` and its transactions) checks `was_received` alone.
"""

from collections.abc import Callable
from uuid import UUID

type ReceivedCheck = Callable[[str, UUID], bool]
type RestoredCheck = Callable[[], bool]
_received_checks: list[ReceivedCheck] = []
_restored_checks: list[RestoredCheck] = []


def register(check: ReceivedCheck, *, restored: RestoredCheck | None = None) -> None:
    if check not in _received_checks:  # AppConfig.ready() can run twice
        _received_checks.append(check)
    if restored is not None and restored not in _restored_checks:
        _restored_checks.append(restored)


def was_received(entity: str, entity_id: UUID) -> bool:
    """Whether an incoming change of `(entity, entity_id)` was applied or held here."""
    return any(check(entity, entity_id) for check in _received_checks)


def was_restored() -> bool:
    """Whether this machine was ever restored from a backup."""
    return any(check() for check in _restored_checks)
