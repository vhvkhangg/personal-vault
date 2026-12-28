"""External payload shapes and adapters for finance."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class RawMail:
    """One raw RFC 5322 mail message fetched from a mailbox."""

    message_id: str
    sent_at: datetime
    data: bytes = field(repr=False)
