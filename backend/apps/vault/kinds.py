"""Which kinds of entry exist and their module default (Pattern: Registry).

Each module registers its kinds in `AppConfig.ready()`:

    kinds.register(Fiction.entry_kind(), public_by_default=True)
    kinds.register(Wallet.entry_kind(), public_by_default=False)
    kinds.register(Account.entry_kind(), public_by_default=Q(account__audience="public"))

A condition (`Q`) is written from `Entry` and must positively select the PUBLIC rows:
negation is refused, because `~Q(...)` also matches NULL and missing child rows, which
would make unknown values PUBLIC. A kind that is not registered is PRIVATE
(docs/privacy.md → fail-closed).
"""

from __future__ import annotations

from django.db.models import Q

# kind → True (PUBLIC), False (PRIVATE) or a condition that selects the PUBLIC rows.
REGISTRY: dict[str, bool | Q] = {}


def _has_negation(condition: Q) -> bool:
    return condition.negated or any(
        isinstance(child, Q) and _has_negation(child) for child in condition.children
    )


def register(kind: str, *, public_by_default: bool | Q) -> None:
    if not (type(public_by_default) is bool or isinstance(public_by_default, Q)):
        raise TypeError(f"public_by_default for {kind!r} must be True, False or a Q")
    if isinstance(public_by_default, Q) and _has_negation(public_by_default):
        raise ValueError(f"the condition for {kind!r} must not use negation (~Q)")
    if kind in REGISTRY:
        if REGISTRY[kind] == public_by_default:
            return  # AppConfig.ready() ran again with the same rule
        raise ValueError(f"Entry kind {kind!r} is already registered with another rule")
    REGISTRY[kind] = public_by_default
