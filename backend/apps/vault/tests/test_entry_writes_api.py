"""Writes on an entry's shared parts over HTTP: names, tags, rating, favourite."""

import json
from typing import Any

import pytest
from django.test import Client

from apps.vault.models import EntryName, Tag
from apps.vault.tests.factories import PRIVATE_KIND, make_entry
from apps.vault.tests.search_helpers import named
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    return getattr(client, method)(
        path, data=json.dumps(body or {}), content_type="application/json"
    )


@pytest.mark.django_db
def test_names_can_be_added_made_primary_and_removed(client_public: Client) -> None:
    entry = named("Tên chính")
    added = send(
        client_public,
        "post",
        f"/api/entries/{entry.pk}/names",
        {"text": "Bí danh", "language": "vi"},
    )
    assert added.status_code == 201
    alias_id = added.json()["id"]
    assert (
        send(client_public, "post", f"/api/names/{alias_id}/primary").json()["is_primary"] is True
    )
    assert client_public.delete(f"/api/names/{alias_id}").status_code == 204
    assert list(EntryName.objects.filter(entry=entry).values_list("text", flat=True)) == [
        "Tên chính"
    ]


@pytest.mark.django_db
def test_a_tag_can_be_put_on_and_taken_off(client_public: Client) -> None:
    entry = make_entry()
    unlock(client_public)  # PUBLIC mode may only use tags some visible entry has already
    he = Tag.objects.get(name="HE")
    assert client_public.put(f"/api/entries/{entry.pk}/tags/{he.pk}").status_code == 204
    assert [t["name"] for t in client_public.get(f"/api/entries/{entry.pk}/tags").json()] == ["HE"]
    assert client_public.delete(f"/api/entries/{entry.pk}/tags/{he.pk}").status_code == 204
    assert client_public.get(f"/api/entries/{entry.pk}/tags").json() == []


@pytest.mark.django_db
def test_rating_and_favourite(client_public: Client) -> None:
    entry = make_entry()
    assert (
        send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": 8}).json()[
            "rating"
        ]
        == 8
    )
    assert (
        send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": None}).json()[
            "rating"
        ]
        is None
    )
    assert (
        send(client_public, "put", f"/api/entries/{entry.pk}/rating", {"rating": 11}).status_code
        == 422
    )
    assert send(
        client_public, "put", f"/api/entries/{entry.pk}/favorite", {"favorite": True}
    ).json()["favorite"]


@pytest.mark.django_db
def test_hidden_entries_answer_like_missing_ones(client_public: Client) -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    he = Tag.objects.get(name="HE")
    for entry_id in (hidden.pk, new_id()):
        answers = [
            send(
                client_public,
                "post",
                f"/api/entries/{entry_id}/names",
                {"text": "X", "language": "vi"},
            ),
            client_public.put(f"/api/entries/{entry_id}/tags/{he.pk}"),
            send(client_public, "put", f"/api/entries/{entry_id}/rating", {"rating": 5}),
            send(client_public, "put", f"/api/entries/{entry_id}/favorite", {"favorite": True}),
        ]
        assert [(a.status_code, a.json()) for a in answers] == [(404, {"detail": "Not found."})] * 4
    assert not EntryName.objects.filter(entry=hidden).exists()


@pytest.mark.django_db
def test_public_mode_can_hide_an_entry_and_learns_nothing(client_public: Client) -> None:
    entry = make_entry()
    hidden = send(client_public, "put", f"/api/entries/{entry.pk}/sensitivity", {"nsfw": True})
    assert (hidden.status_code, hidden.content) == (204, b"")
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 404  # gone from PUBLIC
    again = send(client_public, "put", f"/api/entries/{entry.pk}/sensitivity", {"nsfw": False})
    assert again.status_code == 404  # PUBLIC mode cannot reach it any more, like a missing id
    unlock(client_public)
    shown = send(client_public, "put", f"/api/entries/{entry.pk}/sensitivity", {"nsfw": False})
    assert shown.status_code == 204
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 200
