"""The one JSON form of a stored record: in a bundle and in what is read from a backup, so the two
sides of a comparison are written alike."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID


def encode(value: object) -> object:
    """JSON for values Django stores: ids and decimals as text, times as ISO 8601."""
    if isinstance(value, UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    raise TypeError(type(value).__name__)
