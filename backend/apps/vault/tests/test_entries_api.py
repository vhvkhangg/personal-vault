import pytest
from django.test import Client

from apps.vault.tests.factories import PRIVATE_KIND, PUBLIC_KIND, make_entry
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


@pytest.mark.django_db
def test_list_shows_only_public_entries_in_public_mode(client_public: Client) -> None:
    shown = make_entry(kind=PUBLIC_KIND, rating=8)
    make_entry(kind=PRIVATE_KIND)
    body = client_public.get("/api/entries").json()
    assert body["count"] == 1
    assert body["items"] == [
        {
            "id": str(shown.pk),
            "kind": PUBLIC_KIND,
            "rating": 8,
            "favorite": False,
            "sensitivity": "PUBLIC",
        }
    ]


@pytest.mark.django_db
def test_list_shows_everything_in_private_mode(client_public: Client) -> None:
    make_entry(kind=PUBLIC_KIND)
    hidden = make_entry(kind=PRIVATE_KIND)
    unlock(client_public)
    body = client_public.get("/api/entries").json()
    assert body["count"] == 2
    assert {"id": str(hidden.pk), "sensitivity": "PRIVATE"}.items() <= next(
        item for item in body["items"] if item["id"] == str(hidden.pk)
    ).items()


@pytest.mark.django_db
def test_detail_of_a_hidden_entry_is_a_plain_404(client_public: Client) -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    hidden_response = client_public.get(f"/api/entries/{hidden.pk}")
    missing_response = client_public.get(f"/api/entries/{new_id()}")
    assert hidden_response.status_code == missing_response.status_code == 404
    assert hidden_response.json() == missing_response.json()
    unlock(client_public)
    assert client_public.get(f"/api/entries/{hidden.pk}").status_code == 200


@pytest.mark.django_db
def test_entries_need_a_login() -> None:
    assert Client().get("/api/entries").status_code == 401
