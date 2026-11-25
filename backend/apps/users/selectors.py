"""Reads for `users`. There is at most one account (see models)."""

from __future__ import annotations

from apps.users.models import User


def get_account() -> User | None:
    """Return the vault's single account, or None before it is created."""
    return User.objects.first()
