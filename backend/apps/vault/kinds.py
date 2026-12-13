"""Which kinds of entry exist and their module default (Pattern: Registry).

Each module registers its kinds in `AppConfig.ready()` (other apps import `register`
only; ADR-0005):

    from apps.vault.kinds import register
    register(Fiction.entry_kind(), public_by_default=True)
    register(Wallet.entry_kind(), public_by_default=False)
    register(Person.entry_kind(), public_by_default=Q(person__role__in=["creator"]))

A condition (`Q`) is written from `Entry` and must positively select the PUBLIC rows:
only AND/OR of plain lookups is accepted — negation, XOR, `__isnull`, `=None` and
expressions are refused, because they can match NULL and missing child rows, which
would make unknown values PUBLIC. A kind that is not registered is PRIVATE
(docs/privacy.md → fail-closed).
"""

from __future__ import annotations

import re

from django.db.models import Q, QuerySet

# kind → True (PUBLIC), False (PRIVATE) or a condition that selects the PUBLIC rows.
REGISTRY: dict[str, bool | Q] = {}
# kind → the rows on which a PUBLIC override counts; elsewhere it resolves to PRIVATE
# (people: "Chính tôi" may never be pinned PUBLIC). A kind without a rule may be pinned.
PUBLIC_PIN_RULES: dict[str, Q] = {}
# An unconditional refusal applies to both the stored override and its visibility.
NO_PUBLIC_PIN = Q(pk__in=[])


KIND_FORMAT = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")  # "<app_label>.<model>"


def _is_positive(node: object) -> bool:
    """Accept only shapes known to select rows positively (fail closed on the rest):
    AND/OR of plain `field__lookup=value` pairs. Refused: negation, XOR, NULL tests
    (`__isnull`, `=None`), and querysets or expressions as values or children (they can
    hide a negation, e.g. `pk__in=Child.objects.exclude(...)` or `~Exists(...)`)."""
    if isinstance(node, Q):
        return (
            not node.negated
            and node.connector in (Q.AND, Q.OR)
            and all(_is_positive(child) for child in node.children)
        )
    if isinstance(node, tuple) and len(node) == 2 and isinstance(node[0], str):
        lookup, value = node
        return (
            not lookup.endswith("__isnull")
            and value is not None
            and not isinstance(value, QuerySet)
            and not hasattr(value, "resolve_expression")
        )
    return False


def register(
    kind: str, *, public_by_default: bool | Q, public_pin_allowed: Q | None = None
) -> None:
    """Register a kind's default sensitivity, and optionally where a PUBLIC override
    counts. A `Q` rule reads only the entry's own fields and its own child rows, never
    another entry or its sensitivity: a refused PUBLIC-mode write
    (`services.ensure_still_visible`) would otherwise tell something about it."""
    if not KIND_FORMAT.fullmatch(kind):
        raise ValueError(f"kind {kind!r} must look like '<app_label>.<model>'")
    if not (type(public_by_default) is bool or isinstance(public_by_default, Q)):
        raise TypeError(f"public_by_default for {kind!r} must be True, False or a Q")
    if isinstance(public_by_default, Q) and not _is_positive(public_by_default):
        raise ValueError(
            f"the condition for {kind!r} must be AND/OR of plain lookups "
            "(no negation, XOR, __isnull, =None, querysets or expressions)"
        )
    if public_pin_allowed is not None and not isinstance(public_pin_allowed, Q):
        raise TypeError(f"public_pin_allowed for {kind!r} must be a Q or None")
    if public_pin_allowed is not None and not _is_positive(public_pin_allowed):
        raise ValueError(f"the pin rule for {kind!r} must be AND/OR of plain lookups")
    if kind in REGISTRY:
        if (REGISTRY[kind], PUBLIC_PIN_RULES.get(kind)) == (public_by_default, public_pin_allowed):
            return  # AppConfig.ready() ran again with the same rule
        raise ValueError(f"Entry kind {kind!r} is already registered with another rule")
    REGISTRY[kind] = public_by_default
    if public_pin_allowed is not None:
        PUBLIC_PIN_RULES[kind] = public_pin_allowed
