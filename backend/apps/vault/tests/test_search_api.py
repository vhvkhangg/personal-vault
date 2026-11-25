"""Search over HTTP (docs/modules/vault.md → Slice 7 → API)."""

import json
from typing import Any

import pytest
from django.test import Client

from apps.vault.tests.factories import PRIVATE_KIND
from apps.vault.tests.search_helpers import named
from tests.helpers import make_owner_client


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def post(client: Client, path: str, body: dict[str, Any]) -> Any:
    return client.post(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_global_search_answers_groups(client_public: Client) -> None:
    entry = named("Hoa rơi")
    named("Hoa rơi CANARY-PRIVATE", kind=PRIVATE_KIND)
    body = post(client_public, "/api/search", {"text": "hoa rơi"}).json()
    assert body["more"] is False
    [group] = body["groups"]
    assert (group["module"], group["label"], group["count"]) == ("test", "test", 1)
    assert [item["id"] for item in group["items"]] == [str(entry.pk)]
    assert group["items"][0]["name"] == "Hoa rơi"


@pytest.mark.django_db
def test_module_search_answers_a_page(client_public: Client) -> None:
    entry = named("Hoa rơi")
    body = post(
        client_public, "/api/search/module", {"text": "hoa", "module": "test", "limit": 5}
    ).json()
    assert (body["count"], body["more"]) == (1, False)
    assert [item["id"] for item in body["items"]] == [str(entry.pk)]


@pytest.mark.django_db
def test_module_search_refuses_pages_past_the_cap(client_public: Client) -> None:
    for bad in ({"limit": 101}, {"limit": 0}, {"offset": -1}, {"offset": 101}):
        response = post(client_public, "/api/search/module", {"text": "x", "module": "test", **bad})
        assert response.status_code == 422, bad


@pytest.mark.django_db
def test_search_is_post_only(client_public: Client) -> None:
    assert client_public.get("/api/search").status_code == 405
