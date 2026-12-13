import json
from typing import Any

import pytest
from django.test import Client, RequestFactory
from ninja.errors import HttpError

from apps.users import api, services
from apps.users.selectors import get_account
from apps.users.tests.factories import OWNER_PASSWORD, OWNER_USERNAME, make_account


def csrf_client() -> tuple[Client, str]:
    """A client that enforces CSRF, with the token fetched the way the UI will."""
    client = Client(enforce_csrf_checks=True)
    response = client.get("/api/auth/csrf")
    assert response.status_code == 204
    return client, response.cookies["csrftoken"].value


def post_login(client: Client, token: str, username: str, password: str) -> Any:
    return client.post(
        "/api/auth/login",
        data=json.dumps({"username": username, "password": password}),
        content_type="application/json",
        headers={"X-CSRFToken": token},
    )


@pytest.mark.django_db
def test_login_returns_the_account_and_me_works() -> None:
    account = make_account()
    client, token = csrf_client()
    response = post_login(client, token, OWNER_USERNAME, OWNER_PASSWORD)
    assert response.status_code == 200
    assert response.json() == {"id": str(account.id), "username": OWNER_USERNAME}
    me = client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["id"] == str(account.id)


@pytest.mark.django_db
def test_wrong_password_and_lock_look_the_same() -> None:
    make_account()
    client, token = csrf_client()
    wrong = post_login(client, token, OWNER_USERNAME, "wrong-password-123")
    assert wrong.status_code == 401
    assert wrong.json() == {"detail": api.LOGIN_FAILED}
    for _ in range(services.MAX_FAILED_LOGINS):
        post_login(client, token, OWNER_USERNAME, "wrong-password-123")
    locked = post_login(client, token, OWNER_USERNAME, OWNER_PASSWORD)
    assert locked.status_code == 401
    assert locked.json() == wrong.json()


@pytest.mark.django_db
def test_login_without_csrf_token_is_rejected() -> None:
    make_account()
    client = Client(enforce_csrf_checks=True)
    response = client.post(
        "/api/auth/login",
        data=json.dumps({"username": OWNER_USERNAME, "password": OWNER_PASSWORD}),
        content_type="application/json",
    )
    assert response.status_code == 403
    assert response.json() == {"detail": api.CSRF_FAILED}
    assert client.get("/api/auth/me").status_code == 401


@pytest.mark.django_db
def test_logout_ends_the_session() -> None:
    make_account()
    client, token = csrf_client()
    post_login(client, token, OWNER_USERNAME, OWNER_PASSWORD)
    token = client.cookies["csrftoken"].value  # login rotates the token
    response = client.post("/api/auth/logout", headers={"X-CSRFToken": token})
    assert response.status_code == 204
    assert client.get("/api/auth/me").status_code == 401


@pytest.mark.django_db
def test_me_needs_a_login(client: Client) -> None:
    assert client.get("/api/auth/me").status_code == 401


@pytest.mark.django_db
def test_admin_login_page_is_limited_too(client: Client) -> None:
    make_account()
    for _ in range(services.MAX_FAILED_LOGINS):
        client.post("/admin/login/", {"username": OWNER_USERNAME, "password": "wrong-pw-123"})
    account = get_account()
    assert account is not None
    assert account.locked_until is not None  # the admin form really went through the limit
    client.post("/admin/login/", {"username": OWNER_USERNAME, "password": OWNER_PASSWORD})
    assert client.get("/api/auth/me").status_code == 401


@pytest.mark.django_db
def test_me_refuses_a_missing_account_with_a_fixed_message() -> None:
    # The authentication guard normally runs first. Exercise the handler's fallback.
    with pytest.raises(HttpError) as error:
        api.me(RequestFactory().get("/api/auth/me"))
    assert error.value.status_code == 401
    assert str(error.value) == api.NOT_LOGGED_IN
