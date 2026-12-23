"""Which kinds of entry exist and which can be marked NSFW (Pattern: Registry).

Each module registers its kinds in `AppConfig.ready()` (other apps import `register`
only; ADR-0005):

    from apps.vault.kinds import register
    register(Fiction.entry_kind(), can_be_nsfw=True)
    register(Wallet.entry_kind())

Visibility never reads this registry: an entry is hidden by its `nsfw` mark alone, so a
kind this machine does not know (sent by a newer one) shows like any other.
"""

from __future__ import annotations

import re

REGISTRY: dict[str, bool] = {}  # kind → may its entries be marked NSFW?

KIND_FORMAT = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")  # "<app_label>.<model>"


def register(kind: str, *, can_be_nsfw: bool = False) -> None:
    if not KIND_FORMAT.fullmatch(kind):
        raise ValueError(f"kind {kind!r} must look like '<app_label>.<model>'")
    # Registering the same rule again is fine: AppConfig.ready() can run twice.
    if REGISTRY.setdefault(kind, can_be_nsfw) != can_be_nsfw:
        raise ValueError(f"Entry kind {kind!r} is already registered with another rule")


def can_be_nsfw(kind: str) -> bool:
    return REGISTRY.get(kind, False)
