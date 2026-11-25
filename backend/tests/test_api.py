import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from ninja.security import django_auth

from config.api import ANONYMOUS_OPERATIONS, api


def test_health_endpoint_answers_ok_without_login(client: Client) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_every_operation_requires_login_unless_allowlisted() -> None:
    # The OpenAPI schema marks every operation that needs auth with `security`.
    schema = api.get_openapi_schema()
    open_operations = {
        operation["operationId"]
        for path_item in schema["paths"].values()
        for operation in path_item.values()
        if not operation.get("security")
    }
    assert open_operations == ANONYMOUS_OPERATIONS
    assert api.auth == [django_auth]


@pytest.mark.django_db
def test_api_docs_need_a_staff_login(client: Client) -> None:
    assert client.get("/api/openapi.json").status_code == 302
    assert client.get("/api/docs").status_code == 302


@pytest.mark.django_db
def test_openapi_schema_lists_every_endpoint(client: Client) -> None:
    staff = get_user_model().objects.create_user(
        username="staff", password="x-test-pw-1", is_staff=True
    )
    client.force_login(staff)
    response = client.get("/api/openapi.json")
    assert response.status_code == 200
    assert "/api/health" in response.json()["paths"]
