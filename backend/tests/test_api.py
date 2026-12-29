import json
from collections import defaultdict

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory
from ninja import Schema
from ninja.security import django_auth

from apps.vault import services
from apps.vault.selectors import EntryNotFound, NotFoundError, ReferenceNotFound, TagNotFound
from config.api import ANONYMOUS_OPERATIONS, api


def test_health_endpoint_answers_ok_without_login(client: Client) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_every_operation_requires_login_unless_allowlisted() -> None:
    # The OpenAPI schema marks every operation that needs auth with `security`.
    schema = api.get_openapi_schema()
    operations = [op for path_item in schema["paths"].values() for op in path_item.values()]
    open_operations = {op["operationId"] for op in operations if not op.get("security")}
    assert open_operations == ANONYMOUS_OPERATIONS
    assert api.auth == [django_auth]
    # Protected operations must use the session scheme, not a custom auth that lets anyone in.
    schemes = {str(op["security"]) for op in operations if op["operationId"] not in open_operations}
    assert schemes == {str([{"SessionAuth": []}])}


def test_openapi_component_names_identify_one_json_schema() -> None:
    components = api.get_openapi_schema()["components"]["schemas"]
    by_name: dict[str, list[type[Schema]]] = defaultdict(list)
    seen: set[type[Schema]] = set()
    pending = Schema.__subclasses__()
    while pending:
        schema = pending.pop()
        if schema in seen:
            continue
        seen.add(schema)
        pending.extend(schema.__subclasses__())
        if schema.__module__.startswith("apps.") and schema.__name__ in components:
            by_name[schema.__name__].append(schema)

    # Ninja uses the class name as the key. Equal definitions (e.g. ErrorOut) can share it.
    collisions = {
        name: sorted(schema.__module__ for schema in schemas)
        for name, schemas in by_name.items()
        if len(schemas) > 1
        and len({json.dumps(schema.model_json_schema(), sort_keys=True) for schema in schemas}) > 1
    }
    assert collisions == {}


def test_openapi_keeps_reader_film_and_feed_source_shapes_separate() -> None:
    schemas = api.get_openapi_schema()["components"]["schemas"]
    assert schemas["TreeOut"]["properties"]["sources"]["items"] == {
        "$ref": "#/components/schemas/ReaderSourceOut"
    }
    assert schemas["FilmOut"]["properties"]["adapted_from"]["anyOf"][0] == {
        "$ref": "#/components/schemas/AdaptedFromOut"
    }
    assert set(schemas["AdaptedFromOut"]["properties"]) == {"id", "name"}
    assert "url" in schemas["SourceOut"]["properties"]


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
    paths = response.json()["paths"]
    assert "/api/health" in paths
    assert set(paths["/api/assistant/search"]) == {"post"}
    assert set(paths["/api/notes"]) == {"get", "post"}
    assert set(paths["/api/notes/{entry_id}"]) == {"get", "patch"}
    assert set(paths["/api/collections"]) == {"get", "post"}
    assert set(paths["/api/places"]) == {"get", "post"}
    assert set(paths["/api/places/{entry_id}"]) == {"get", "patch"}
    for endpoint, methods in {
        "/api/feed/sources": {"get", "post"},
        "/api/feed/sources/{entry_id}": {"get", "patch"},
        "/api/feed/fetch": {"post"},
        "/api/feed/items": {"get"},
        "/api/feed/items/save": {"post"},
        "/api/feed/articles": {"get", "post"},
        "/api/feed/articles/{entry_id}": {"get", "patch"},
    }.items():
        assert set(paths[endpoint]) == methods
    assert {item["name"] for item in paths["/api/feed/items"]["get"]["parameters"]} == {
        "source",
        "since",
        "limit",
        "offset",
    }
    for endpoint in ("/api/feed/sources", "/api/feed/articles"):
        assert {item["name"] for item in paths[endpoint]["get"]["parameters"]} == {
            "tags",
            "favorite",
            "limit",
            "offset",
        }
    assert set(paths["/api/provinces"]) == {"get"}
    assert set(paths["/api/provinces/{province_id}/wards"]) == {"get"}
    assert {item["name"] for item in paths["/api/places"]["get"]["parameters"]} == {
        "type",
        "status",
        "province",
        "country",
        "tags",
        "favorite",
        "limit",
        "offset",
    }
    assert set(paths["/api/collections/{entry_id}"]) == {"get", "patch"}
    assert set(paths["/api/collections/{entry_id}/items"]) == {"get", "post"}
    assert set(paths["/api/collection-items/{item_id}"]) == {"patch", "delete"}
    assert set(paths["/api/media"]) == {"get", "post"}
    assert set(paths["/api/media/trash"]) == {"get"}
    assert set(paths["/api/media/trash/{media_id}/restore"]) == {"post"}
    assert set(paths["/api/media/trash/{media_id}"]) == {"delete"}
    assert set(paths["/api/media/{media_id}"]) == {"patch", "delete"}
    assert set(paths["/api/media/{media_id}/file"]) == {"get"}
    assert set(paths["/api/media/{media_id}/small"]) == {"get"}
    original = paths["/api/media/{media_id}/file"]["get"]["responses"]["200"]["content"]
    assert set(original) == {"image/jpeg", "image/png", "image/webp", "image/gif"}
    thumbnail = paths["/api/media/{media_id}/small"]["get"]["responses"]["200"]["content"]
    assert thumbnail == {"image/webp": {"schema": {"type": "string", "format": "binary"}}}
    multipart = paths["/api/media"]["post"]["requestBody"]["content"]
    assert set(multipart["multipart/form-data"]["schema"]["properties"]) == {
        "entry",
        "files",
    }
    assert {item["name"] for item in paths["/api/collections"]["get"]["parameters"]} == {
        "tags",
        "favorite",
        "limit",
        "offset",
    }
    assert {item["name"] for item in paths["/api/notes"]["get"]["parameters"]} == {
        "tags",
        "favorite",
        "limit",
        "offset",
    }
    assert set(paths["/api/wallets/{entry_id}/checks"]) == {"get", "post"}
    assert set(paths["/api/wallets/{entry_id}/checks/{check_id}"]) == {"get", "delete"}
    assert set(paths["/api/ledger"]) == {"get", "post"}
    assert set(paths["/api/ledger/{entry_id}"]) == {"get", "patch", "delete"}
    assert set(paths["/api/ledger/report"]) == {"get"}
    assert set(paths["/api/ledger/review"]) == {"get"}
    assert set(paths["/api/recurring"]) == {"get", "post"}
    assert set(paths["/api/recurring/{recurring_id}"]) == {"get", "patch", "delete"}
    assert set(paths["/api/recurring/{recurring_id}/turns/{due_on}"]) == {"post"}
    assert set(paths["/api/bank-mail"]) == {"get"}
    assert {item["name"] for item in paths["/api/bank-mail"]["get"]["parameters"]} == {
        "skipped_page"
    }
    assert set(paths["/api/bank-mail/read"]) == {"post"}
    assert set(paths["/api/bank-mail/read"]["post"]["responses"]) == {"200", "400", "409"}
    assert set(paths["/api/bank-mail/{mail_id}"]) == {"post"}
    assert set(paths["/api/budgets"]) == {"get", "put"}
    assert {item["name"] for item in paths["/api/budgets"]["get"]["parameters"]} == {
        "month",
        "currency",
    }
    report = paths["/api/ledger/report"]["get"]
    assert set(report["responses"]) == {"200", "400"}
    assert {item["name"] for item in report["parameters"]} == {
        "kind",
        "date",
        "month",
        "from",
        "to",
        "year",
    }
    assert all(item["required"] is False for item in report["parameters"])
    assert {item["name"] for item in paths["/api/ledger"]["get"]["parameters"]} == {
        "wallet",
        "flow",
        "category",
        "from",
        "to",
        "limit",
        "offset",
    }


def test_domain_errors_map_to_fixed_answers() -> None:
    # One place (config/api.py): not-found errors are one 404, every other domain error a
    # 400 with the class's fixed text, never a value of the record.
    request = RequestFactory().get("/api/x")
    for error in (EntryNotFound(), TagNotFound(), ReferenceNotFound(), services.GroupNotFound()):
        response = api.on_exception(request, error)
        assert (response.status_code, json.loads(response.content)) == (
            404,
            {"detail": NotFoundError.public_message},
        )
    response = api.on_exception(request, services.InvalidName())
    assert response.status_code == 400
    assert json.loads(response.content) == {"detail": services.InvalidName.public_message}

    from apps.finance import services as finance_services

    busy = api.on_exception(request, finance_services.MailReadBusy())
    assert busy.status_code == 409
    assert json.loads(busy.content) == {"detail": finance_services.MailReadBusy.public_message}
