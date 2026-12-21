"""Cross-app test helpers: a logged-in owner client and PRIVATE mode. Synthetic data."""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.test import Client

from apps.users import services as user_services
from shared.privacy import PrivacyMode

OWNER_USERNAME = "owner"
OWNER_PASSWORD = "correct-horse-battery-staple"  # synthetic test value
PIN = "271828"


def make_owner_client() -> Client:
    """The single account with a PIN, logged in, in PUBLIC mode."""
    account = get_user_model().objects.create_superuser(
        username=OWNER_USERNAME, password=OWNER_PASSWORD
    )
    user_services.set_pin(
        password=OWNER_PASSWORD,
        new_pin=PIN,
        now=user_services.clock.now(),
        mode=PrivacyMode.PUBLIC,
    )
    client = Client()
    client.force_login(account)
    return client


def unlock(client: Client) -> None:
    """Enter the PIN, as the owner does, to switch the session to PRIVATE."""
    response = client.post("/privacy/unlock/", {"pin": PIN, "next": "/admin/"})
    assert response.status_code == 302


def form_token(response: Any) -> dict[str, str]:
    """Read the hidden stale-check token field from a rendered admin change response."""
    from apps.vault.admin_kit import STALE_CHECK_FIELD

    value = response.context["adminform"].form[STALE_CHECK_FIELD].value()
    assert isinstance(value, str)
    assert value
    return {STALE_CHECK_FIELD: value}


def change_token(client: Client, url: str) -> dict[str, str]:
    """Open an admin change page and return its hidden stale-check token field."""
    response = client.get(url)
    assert response.status_code == 200
    return form_token(response)
