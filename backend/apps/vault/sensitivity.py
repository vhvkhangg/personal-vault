"""Effective sensitivity: the only place the resolution order is written.

1. `nsfw` → PRIVATE.  2. Kind not registered on this machine → PRIVATE (a newer
machine may have rules this one does not know).  3. Per-record override → that value; a
PUBLIC override only where the kind's pin rule allows it, else PRIVATE.
4. Registered module default → that value.

Three forms that must always agree (a property test checks it): a database condition for
querysets, a function for one record, and a `pv_effective_public` annotation for
lists. All accept only registry values that are exactly True or a `Q`; anything else is
PRIVATE.
"""

from __future__ import annotations

from django.db.models import BooleanField, ExpressionWrapper, Q, QuerySet

from apps.vault import kinds
from apps.vault.models import Entry
from shared.privacy import Sensitivity

PUBLIC_FLAG = "pv_effective_public"  # annotation added by `with_sensitivity`


def _public_condition() -> Q:
    public = Q(pk__in=[])  # matches nothing; widened below kind by kind
    for kind, default in kinds.REGISTRY.items():
        by_override = Q(kind=kind, sensitivity_override=Sensitivity.PUBLIC)
        if kind in kinds.PUBLIC_PIN_RULES:
            by_override &= kinds.PUBLIC_PIN_RULES[kind]
        if default is True:
            by_default = Q(kind=kind, sensitivity_override__isnull=True)
        elif isinstance(default, Q):
            by_default = Q(kind=kind, sensitivity_override__isnull=True) & default
        else:
            by_default = Q(pk__in=[])
        public |= by_override | by_default
    return public & Q(nsfw=False)


def public_entries() -> QuerySet[Entry]:
    """All entries that resolve to PUBLIC, as one database query."""
    return Entry.objects.filter(_public_condition())


def with_sensitivity[QS: QuerySet[Entry]](queryset: QS) -> QS:
    """Annotate each row with `pv_effective_public` in the same query (no query per row)."""
    flag = ExpressionWrapper(Q(pk__in=public_entries().values("pk")), BooleanField())
    return queryset.annotate(**{PUBLIC_FLAG: flag})


def effective_sensitivity(entry: Entry) -> Sensitivity:
    if entry.nsfw or entry.kind not in kinds.REGISTRY:
        return Sensitivity.PRIVATE
    if entry.sensitivity_override is not None:
        pin_rule = kinds.PUBLIC_PIN_RULES.get(entry.kind)
        pinned_public = entry.sensitivity_override == Sensitivity.PUBLIC
        if pinned_public and pin_rule is not None:
            allowed = Entry.objects.filter(pin_rule, pk=entry.pk).exists()
            return Sensitivity.PUBLIC if allowed else Sensitivity.PRIVATE
        return Sensitivity(entry.sensitivity_override)
    default = kinds.REGISTRY[entry.kind]
    if default is True:
        return Sensitivity.PUBLIC
    if isinstance(default, Q) and Entry.objects.filter(default, pk=entry.pk).exists():
        return Sensitivity.PUBLIC
    return Sensitivity.PRIVATE


def rule_uses_only_fields(entry: Entry, *, fields: set[str]) -> bool:
    """Whether sensitivity can be checked without rows beyond these fields."""
    rule = (
        kinds.REGISTRY.get(entry.kind)
        if entry.sensitivity_override is None
        else kinds.PUBLIC_PIN_RULES.get(entry.kind)
    )
    return not isinstance(rule, Q) or _uses_only_fields(rule, fields)


def _uses_only_fields(rule: Q, fields: set[str]) -> bool:
    return all(
        _uses_only_fields(child, fields)
        if isinstance(child, Q)
        else (
            isinstance(child, tuple)
            and len(child) == 2
            and isinstance(child[0], str)
            and (child[0] in fields or child[0].rpartition("__")[0] in fields)
        )
        for child in rule.children
    )


def annotated_sensitivity(entry: Entry) -> Sensitivity:
    """Read the `pv_effective_public` annotation; a row without it is PRIVATE (fail-closed)."""
    return Sensitivity.PUBLIC if getattr(entry, PUBLIC_FLAG, False) is True else Sensitivity.PRIVATE
