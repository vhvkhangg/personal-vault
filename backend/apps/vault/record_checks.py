"""Optional checks of a record that sync writes (Pattern: Registry).

A received one (`register`, `register_delete`): cross-record rules, run inside the sync write
savepoint. Raise IntegrityError to use the existing clash queue, including its retry and
conflict-resolution paths.

One the owner mixed from two versions (`register_edit`), which neither machine had: the rules a
service has for that edit, against what is here now. Raise the service's own `VaultError`.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from django.db.models import Model

from shared.privacy import PrivacyMode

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


@dataclass(frozen=True)
class Edit[M: Model]:
    """A record as it would be, not written yet."""

    row: M  # a module's row has the entry's own fields too
    children: Mapping[type[Model], Sequence[Model]]
    mode: PrivacyMode
    now: datetime


_edit_checks: dict[type[Model], Callable[[Edit[Any]], None]] = {}


def register_edit[M: Model](model: type[M], check: Callable[[Edit[M]], None]) -> None:
    _edit_checks[model] = check


def check_edit(edit: Edit[Any]) -> None:
    """Raises the refusal of the row's own rules; changes nothing."""
    check = _edit_checks.get(type(edit.row))
    if check is not None:
        check(edit)
