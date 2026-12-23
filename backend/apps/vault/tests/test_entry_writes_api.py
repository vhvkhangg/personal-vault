"""Writes on an entry's shared parts over HTTP: names, tags, rating, favourite."""

import json
from typing import Any

import pytest
from django.test import Client

from apps.vault.models import Entry, EntryName, Tag
from apps.vault.selectors import NotFoundError
from apps.vault.services import KindCannotBeNsfw, NsfwNeedsPin
from apps.vault.tests.factories import PLAIN_KIND, make_entry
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
    hidden = make_entry(nsfw=True)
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
        assert [(a.status_code, a.json()) for a in answers] == [
            (404, {"detail": NotFoundError.public_message})
        ] * 4
    assert not EntryName.objects.filter(entry=hidden).exists()


@pytest.mark.django_db
def test_the_nsfw_mark_is_set_and_cleared_only_with_the_pin(client_public: Client) -> None:
    entry = make_entry()
    path = f"/api/entries/{entry.pk}/nsfw"
    in_section = f"/api/nsfw/entries/{entry.pk}/nsfw"
    for unlocked in (False, True):  # the normal path refuses with the PIN too
        if unlocked:
            unlock(client_public)
        for nsfw in (True, False):
            refused = send(client_public, "put", path, {"nsfw": nsfw})
            assert (refused.status_code, refused.json()) == (
                400,
                {"detail": NsfwNeedsPin.public_message},
            )
    assert Entry.objects.get(pk=entry.pk).rev == entry.rev  # nothing was written
    marked = send(client_public, "put", in_section, {"nsfw": True})
    assert (marked.status_code, marked.content) == (204, b"")
    client_public.post("/privacy/lock/")
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 404
    again = send(client_public, "put", path, {"nsfw": False})
    assert (again.status_code, again.json()) == (404, {"detail": NotFoundError.public_message})
    assert send(client_public, "put", in_section, {"nsfw": False}).status_code == 403
    unlock(client_public)
    assert send(client_public, "put", in_section, {"nsfw": False}).status_code == 204
    client_public.post("/privacy/lock/")
    assert client_public.get(f"/api/entries/{entry.pk}").status_code == 200


@pytest.mark.django_db
def test_a_kind_that_cannot_be_nsfw_refuses_the_mark(client_public: Client) -> None:
    entry = make_entry(kind=PLAIN_KIND)
    unlock(client_public)
    refused = send(client_public, "put", f"/api/nsfw/entries/{entry.pk}/nsfw", {"nsfw": True})
    assert (refused.status_code, refused.json()) == (
        400,
        {"detail": KindCannotBeNsfw.public_message},
    )
    assert Entry.objects.get(pk=entry.pk).nsfw is False


@pytest.mark.django_db
def test_more_hidden_ids_answer_like_missing_ones(client_public: Client) -> None:
    hidden = named("Riêng CANARY-PRIVATE", "Bí danh CANARY-PRIVATE", nsfw=True)
    alias = hidden.names.get(is_primary=False)
    he = Tag.objects.get(name="HE")
    for entry_id, name_id in ((hidden.pk, alias.pk), (new_id(), new_id())):
        answers = [
            client_public.delete(f"/api/names/{name_id}"),
            send(client_public, "post", f"/api/names/{name_id}/primary"),
            client_public.delete(f"/api/entries/{entry_id}/tags/{he.pk}"),
            send(client_public, "put", f"/api/entries/{entry_id}/nsfw", {"nsfw": True}),
        ]
        assert [(a.status_code, a.json()) for a in answers] == [
            (404, {"detail": NotFoundError.public_message})
        ] * 4
    assert hidden.names.count() == 2
