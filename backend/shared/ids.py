"""Identifiers. Every primary key and sync revision is a UUIDv7 (ADR-0003)."""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

# The sync revision of seeded rows (fixed-id tags, platforms, reference rows): the same
# on both machines, so an unedited seeded row never looks changed (docs/modules/sync.md).
SEED_REV = uuid.UUID("00000000-0000-7000-8000-000000000001")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def new_id() -> uuid.UUID:
    """Return a new time-ordered UUIDv7."""
    return uuid.uuid7()


def made_at(value: uuid.UUID) -> datetime | None:
    """Return the aware UTC moment inside a UUIDv7, or None for another version."""
    if value.version != 7:
        return None
    return _EPOCH + timedelta(milliseconds=value.time)


def derived_id(at: datetime, text: str) -> uuid.UUID:
    """Derive a deterministic UUIDv7 whose embedded UTC moment is `at` and whose lower bits
    come from `text`."""
    if at.tzinfo is None:
        raise ValueError("derived_id requires an aware datetime")
    ms = int((at.astimezone(UTC) - _EPOCH) // timedelta(milliseconds=1))
    if not 0 <= ms < (1 << 48):
        raise ValueError("derived_id timestamp out of UUIDv7 range")
    prefix = ms.to_bytes(6, "big")
    digest = hashlib.sha256(prefix + text.encode("utf-8")).digest()
    raw = bytearray(prefix)
    raw.append(0x70 | (digest[0] & 0x0F))
    raw.append(digest[1])
    raw.append(0x80 | (digest[2] & 0x3F))
    raw.extend(digest[3:10])
    return uuid.UUID(bytes=bytes(raw))


def next_rev(base: uuid.UUID, change: str) -> uuid.UUID:
    """Derive a deterministic UUIDv7 rev from `base` and `change`.

    Why: the same change applied to the same version on two machines yields one version, so
    sync skips it instead of raising a conflict between equal rows. Keeps `base`'s first
    48 bits (the timestamp) and sets version 7 and the RFC variant (ADR-0003). Use only for
    a deterministic change whose result depends on nothing beyond `base` and `change`;
    `change` must name everything else the change depends on (for example the id of the
    deleted row), otherwise two different changes pass for one. Everything else uses
    `new_id()`.
    """
    digest = hashlib.sha256(base.bytes + change.encode("utf-8")).digest()
    raw = bytearray(base.bytes[:6])
    raw.append(0x70 | (digest[0] & 0x0F))
    raw.append(digest[1])
    raw.append(0x80 | (digest[2] & 0x3F))
    raw.extend(digest[3:10])
    return uuid.UUID(bytes=bytes(raw))
