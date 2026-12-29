"""Stale-state tokens hashed from record ids, revisions and NSFW marks."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from hashlib import sha256

from django.db.models import Model


def state_token(parts: Iterable[Sequence[object]]) -> str:
    """Hash an ordered sequence of record tuples into a stale-state token."""
    encoded = [[str(value) for value in row] for row in parts]
    return sha256(json.dumps(encoded, separators=(",", ":")).encode("utf-8")).hexdigest()


def record_token(rows: Iterable[Model]) -> str:
    """Hash the id, revision and NSFW mark of the rows a change form shows (sync can bring the
    mark without a new revision)."""
    return state_token((row.pk, getattr(row, "rev", ""), getattr(row, "nsfw", "")) for row in rows)
