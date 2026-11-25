"""Test helpers for `vault`. Synthetic data only.

There is no create service for a bare `Entry` (each module creates its own child type),
so tests that only need the shared fields create `Entry` rows directly.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from django.db.models import Q

from apps.vault import kinds
from apps.vault.models import Entry
from shared.privacy import Sensitivity

PUBLIC_KIND = "test.public_kind"
PRIVATE_KIND = "test.private_kind"
CONDITIONAL_KIND = "test.conditional_kind"  # PUBLIC by default only when rating >= 5
# PUBLIC by default only when the (test-app) child row says so: covers entries that have
# no child row at all, where the LEFT JOIN gives NULL.
JOINED_KIND = "test.joined_kind"
UNKNOWN_KIND = "test.unregistered_kind"

TEST_KINDS: dict[str, bool | Q] = {
    PUBLIC_KIND: True,
    PRIVATE_KIND: False,
    CONDITIONAL_KIND: Q(rating__gte=5),
    JOINED_KIND: Q(canarynote__body__startswith="shown"),
}


@contextmanager
def registered_test_kinds() -> Iterator[None]:
    saved = dict(kinds.REGISTRY)
    kinds.REGISTRY.update(TEST_KINDS)
    try:
        yield
    finally:
        kinds.REGISTRY.clear()
        kinds.REGISTRY.update(saved)


def make_entry(
    *,
    kind: str = PUBLIC_KIND,
    override: Sensitivity | None = None,
    nsfw: bool = False,
    rating: int | None = None,
) -> Entry:
    return Entry.objects.create(kind=kind, sensitivity_override=override, nsfw=nsfw, rating=rating)
