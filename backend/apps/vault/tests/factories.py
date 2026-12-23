"""Test helpers for `vault`. Synthetic data only.

There is no create service for a bare `Entry` (each module creates its own child type),
so tests that only need the shared fields create `Entry` rows directly.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from apps.vault import kinds
from apps.vault.models import Entry

MARKABLE_KIND = "test.markable_kind"  # may be marked NSFW, like a story
PLAIN_KIND = "test.plain_kind"  # may not, like a note
UNKNOWN_KIND = "test.unregistered_kind"

TEST_KINDS = {MARKABLE_KIND: True, PLAIN_KIND: False}


@contextmanager
def registered_test_kinds() -> Iterator[None]:
    saved = dict(kinds.REGISTRY)
    kinds.REGISTRY.update(TEST_KINDS)
    try:
        yield
    finally:
        kinds.REGISTRY.clear()
        kinds.REGISTRY.update(saved)


def force_nsfw(entry: Entry) -> None:
    """Put the mark on a row of any kind, past the services: reads hide it by the mark
    alone, whatever the kind."""
    Entry.objects.filter(pk=entry.pk).update(nsfw=True)
    entry.nsfw = True


def make_entry(
    *, kind: str = MARKABLE_KIND, nsfw: bool = False, rating: int | None = None
) -> Entry:
    return Entry.objects.create(kind=kind, nsfw=nsfw, rating=rating)
