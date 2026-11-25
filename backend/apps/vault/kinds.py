"""Which kinds of entry exist and their module default (Pattern: Registry).

Each module registers its kinds in `AppConfig.ready()` (other apps import `register`
only; ADR-0005):

    from apps.vault.kinds import register
    register(Fiction.entry_kind(), public_by_default=True)
    register(Wallet.entry_kind(), public_by_default=False)
    register(Account.entry_kind(), public_by_default=Q(account__audience="public"))

A condition (`Q`) is written from `Entry` and must positively select the PUBLIC rows:
negation and `__isnull` lookups are refused, because they match NULL and missing child
rows, which would make unknown values PUBLIC. A kind that is not registered is PRIVATE
(docs/privacy.md → fail-closed).
"""

from __future__ import annotations

import re

from django.db.models import Q

# kind → True (PUBLIC), False (PRIVATE) or a condition that selects the PUBLIC rows.
REGISTRY: dict[str, bool | Q] = {}


KIND_FORMAT = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")  # "<app_label>.<model>"


def _matches_unknowns(condition: object) -> bool:
    """True if any part of the condition is negated or tests for NULL."""
    if getattr(condition, "negated", False):
        return True
    if isinstance(condition, tuple) and len(condition) == 2:
        lookup, _value = condition
        return isinstance(lookup, str) and lookup.endswith("__isnull")
    children = getattr(condition, "children", None) or []
    return any(_matches_unknowns(child) for child in children)


def register(kind: str, *, public_by_default: bool | Q) -> None:
    if not KIND_FORMAT.match(kind):
        raise ValueError(f"kind {kind!r} must look like '<app_label>.<model>'")
    if not (type(public_by_default) is bool or isinstance(public_by_default, Q)):
        raise TypeError(f"public_by_default for {kind!r} must be True, False or a Q")
    if isinstance(public_by_default, Q) and _matches_unknowns(public_by_default):
        raise ValueError(f"the condition for {kind!r} must not use negation or __isnull")
    if kind in REGISTRY:
        if REGISTRY[kind] == public_by_default:
            return  # AppConfig.ready() ran again with the same rule
        raise ValueError(f"Entry kind {kind!r} is already registered with another rule")
    REGISTRY[kind] = public_by_default
