"""Which kinds of entry exist and their module default (Pattern: Registry).

Each module registers its kinds in `AppConfig.ready()`:

    kinds.register(Fiction.entry_kind(), public_by_default=True)
    kinds.register(Wallet.entry_kind(), public_by_default=False)
    kinds.register(Account.entry_kind(), public_by_default=Q(account__audience="public"))

A condition (`Q`) is written from `Entry`, for modules whose default depends on a field.
A kind that is not registered is PRIVATE (docs/privacy.md → fail-closed).
"""

from __future__ import annotations

from django.db.models import Q

# kind → True (PUBLIC), False (PRIVATE) or a condition that selects the PUBLIC rows.
REGISTRY: dict[str, bool | Q] = {}


def register(kind: str, *, public_by_default: bool | Q) -> None:
    if kind in REGISTRY:
        raise ValueError(f"Entry kind {kind!r} is already registered")
    REGISTRY[kind] = public_by_default
