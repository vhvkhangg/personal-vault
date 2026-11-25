"""Identifiers. Every primary key and sync revision is a UUIDv7 (ADR-0003)."""

import uuid


def new_id() -> uuid.UUID:
    """Return a new time-ordered UUIDv7."""
    return uuid.uuid7()
