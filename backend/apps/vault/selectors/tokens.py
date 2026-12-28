"""Stale-state tokens hashed from record ids, revisions and NSFW marks."""

from __future__ import annotations

import json
from collections.abc import Iterable
from hashlib import sha256

from django.db.models import Model


def record_token(rows: Iterable[Model]) -> str:
    """Hash the id, revision and NSFW mark of the rows a change form shows (sync can bring the
    mark without a new revision)."""
    parts = [
        [str(row.pk), str(getattr(row, "rev", "")), str(getattr(row, "nsfw", ""))] for row in rows
    ]
    return sha256(json.dumps(parts, separators=(",", ":")).encode("utf-8")).hexdigest()
