"""Cross-app test helpers: a logged-in owner client and PRIVATE mode. Synthetic data."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpRequest, HttpResponse
from django.test import Client, override_settings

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


class Meanwhile:
    """Innermost middleware: `act` happens once, when the view has made its answer and before
    the other middleware sees it."""

    act: ClassVar[Callable[[], object] | None] = None

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        act, Meanwhile.act = Meanwhile.act, None
        if act is not None:
            act()
        return response


def while_answering(client: Client, act: Callable[[], object]) -> None:
    """Let `act` happen while the next request of `client` is answered."""
    with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, "tests.helpers.Meanwhile"]):
        client.handler.load_middleware()
    Meanwhile.act = act


def lock_in_another_tab(client: Client) -> None:
    """The lock button in another tab of the same browser, which shares its cookies."""
    other = Client()
    other.cookies["sessionid"] = str(client.session.session_key)
    assert other.post("/privacy/lock/").status_code == 302
    client.cookies["sessionid"] = other.cookies["sessionid"].value


def assert_pin_page(response: Any, *, back_to: str) -> None:
    """The answer leads to the PIN page and from there to `back_to`, and holds nothing else."""
    assert response.status_code == 302
    assert response["Location"] == f"/privacy/unlock/?{urlencode({'next': back_to})}"
    assert response.content == b""
    assert "CANARY-PRIVATE" not in f"{response.serialize_headers()!r}{response.cookies}"
    assert "no-store" in response["Cache-Control"]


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


def _hidden_delete_token(response: Any) -> dict[str, str]:
    from apps.vault.admin_kit import STALE_CHECK_FIELD

    assert response.status_code == 200
    match = re.search(
        rf'<input type="hidden" name="{STALE_CHECK_FIELD}" value="([^"]+)">',
        response.content.decode(),
    )
    assert match is not None
    return {STALE_CHECK_FIELD: match.group(1)}


def delete_token(client: Client, url: str) -> dict[str, str]:
    """Open an admin delete confirmation page and return its hidden stale-check token field."""
    return _hidden_delete_token(client.get(url))


def bulk_delete_token(client: Client, url: str, ids: Iterable[object]) -> dict[str, str]:
    """Open an admin bulk-delete confirmation page and return its hidden stale-check token."""
    from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME

    response = client.post(
        url,
        {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(pk) for pk in ids]},
    )
    return _hidden_delete_token(response)


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current
