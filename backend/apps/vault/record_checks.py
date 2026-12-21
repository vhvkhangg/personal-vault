"""Optional cross-record checks for incoming sync writes and deletes (Pattern: Registry).

The checks run inside the sync write savepoint. Raise IntegrityError to use the
existing clash queue, including its retry and conflict-resolution paths.
"""

from collections.abc import Callable
from typing import cast
from uuid import UUID

from django.db.models import Model

_checks: dict[type[Model], Callable[[Model], None]] = {}
_delete_checks: dict[type[Model], Callable[[UUID], None]] = {}


def register[M: Model](model: type[M], check: Callable[[M], None]) -> None:
    # The writer dispatches on the same model type used to register the callback.
    _checks[model] = cast(Callable[[Model], None], check)


def register_delete(model: type[Model], check: Callable[[UUID], None]) -> None:
    _delete_checks[model] = check


def check_received(row: Model) -> None:
    check = _checks.get(type(row))
    if check is not None:
        check(row)


def check_received_delete(model: type[Model], pk: UUID) -> None:
    check = _delete_checks.get(model)
    if check is not None:
        check(pk)
