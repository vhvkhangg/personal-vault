"""Identifiers. Every primary key and sync revision is a UUIDv7 (ADR-0003)."""

import uuid

# The sync revision of seeded rows (fixed-id tags, platforms, reference rows): the same
# on both machines, so an unedited seeded row never looks changed (docs/modules/sync.md).
SEED_REV = uuid.UUID("00000000-0000-7000-8000-000000000001")


def new_id() -> uuid.UUID:
    """Return a new time-ordered UUIDv7."""
    return uuid.uuid7()
