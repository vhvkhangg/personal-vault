"""Clock adapter: code asks a `Clock` for the time so tests can control it.

Pattern: Adapter — the system clock sits behind a one-method Protocol.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the current time, timezone-aware, in UTC."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)
