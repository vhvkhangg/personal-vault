"""Test helpers for `users`. Synthetic data only."""

from __future__ import annotations

from django.contrib.auth import get_user_model

from apps.users.models import User

OWNER_USERNAME = "owner"
OWNER_PASSWORD = "correct-horse-battery-staple"  # synthetic test value


def make_account() -> User:
    """Create the single account (Django's own creation path, as `createsuperuser`)."""
    user: User = get_user_model().objects.create_superuser(
        username=OWNER_USERNAME, password=OWNER_PASSWORD
    )
    return user
