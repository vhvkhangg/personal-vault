"""Effective sensitivity: the only place the resolution order is written.

1. `nsfw` → PRIVATE.  2. Per-record override → that value.
3. Registered module default → that value.  4. Anything else → PRIVATE.

Two forms that must always agree (a property test checks it): a database condition for
querysets, and a function for one record.
"""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.vault import kinds
from apps.vault.models import Entry
from shared.privacy import Sensitivity


def public_entries() -> QuerySet[Entry]:
    """All entries that resolve to PUBLIC, as one database query."""
    public = Q(sensitivity_override=Sensitivity.PUBLIC)
    for kind, default in kinds.REGISTRY.items():
        if default is False:
            continue
        by_default = Q(sensitivity_override__isnull=True, kind=kind)
        if isinstance(default, Q):
            by_default &= default
        public |= by_default
    return Entry.objects.filter(public, nsfw=False)


def effective_sensitivity(entry: Entry) -> Sensitivity:
    if entry.nsfw:
        return Sensitivity.PRIVATE
    if entry.sensitivity_override is not None:
        return Sensitivity(entry.sensitivity_override)
    default = kinds.REGISTRY.get(entry.kind, False)
    if default is True:
        return Sensitivity.PUBLIC
    if isinstance(default, Q) and Entry.objects.filter(default, pk=entry.pk).exists():
        return Sensitivity.PUBLIC
    return Sensitivity.PRIVATE
