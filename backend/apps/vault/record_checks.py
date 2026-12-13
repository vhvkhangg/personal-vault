"""Optional cross-record checks for incoming sync writes (Pattern: Registry).

The checks run inside the sync write savepoint. Raise IntegrityError to use the
existing clash queue, including its retry and conflict-resolution paths.
"""

from collections.abc import Callable
from typing import cast

from django.db.models import Model

_checks: dict[type[Model], Callable[[Model], None]] = {}


def register[M: Model](model: type[M], check: Callable[[M], None]) -> None:
    # The writer dispatches on the same model type used to register the callback.
    _checks[model] = cast(Callable[[Model], None], check)


def check_received(row: Model) -> None:
    check = _checks.get(type(row))
    if check is not None:
        check(row)
