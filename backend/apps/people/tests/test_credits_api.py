"""Credits and "Chuyển thể từ" over HTTP (docs/modules/people.md → Slice 5 → API)."""

import json
from typing import Any
from uuid import UUID

import pytest
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.film import services as film
from apps.film.tests.factories import T0, make_film
from apps.people import services
from apps.people.models import CreditRole, PersonRole
from apps.people.tests.factories import PRIVATE, make_person
from apps.vault.selectors import NotFoundError
from tests.helpers import make_owner_client

NOT_FOUND = {"detail": NotFoundError.public_message}


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any]) -> Any:
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_credit_a_person_and_read_it_from_both_ends(client_public: Client) -> None:
    movie, actor = make_film("Phim thử"), make_person("Diễn viên thử")
    added = send(client_public, "post", f"/api/works/{movie.pk}/credits", {
        "person": str(actor.pk), "role": "actor", "character": "Vai chính",
    })  # fmt: skip
    assert added.status_code == 201
    body = added.json()
    assert (body["role"], body["character"], body["position"]) == ("actor", "Vai chính", 1)
    assert body["person"] == {"id": str(actor.pk), "name": "Diễn viên thử", "role": "creator"}
    assert body["work"] == {"id": str(movie.pk), "kind": "film.film", "name": "Phim thử"}
    listed = client_public.get(f"/api/works/{movie.pk}/credits").json()
    assert [c["id"] for c in listed] == [body["id"]]
    works = client_public.get(f"/api/people/{actor.pk}/works").json()
    assert [w["work"]["id"] for w in works] == [str(movie.pk)]
    films = client_public.get(f"/api/film?person={actor.pk}").json()["items"]
    assert [f["id"] for f in films] == [str(movie.pk)]
    changed = send(client_public, "patch", f"/api/credits/{body['id']}", {"character": "Vai phụ"})
    assert (changed.status_code, changed.json()["character"]) == (200, "Vai phụ")
    moved = send(client_public, "patch", f"/api/credits/{body['id']}", {"position": 4})
    assert (moved.status_code, moved.json()["position"]) == (200, 1)  # past the last: the last
    assert client_public.delete(f"/api/credits/{body['id']}").status_code == 204
    assert client_public.get(f"/api/works/{movie.pk}/credits").json() == []


@pytest.mark.django_db
def test_bad_credits_are_refused(client_public: Client) -> None:
    story, writer = make_fiction(), make_person()
    path = f"/api/works/{story.pk}/credits"
    wrong_role = send(client_public, "post", path, {"person": str(writer.pk), "role": "actor"})
    assert wrong_role.status_code == 400
    unknown = send(client_public, "post", path, {"person": str(writer.pk), "role": "hero"})
    assert unknown.status_code == 422
    first = {"person": str(writer.pk), "role": "author"}
    assert send(client_public, "post", path, first).status_code == 201
    assert send(client_public, "post", path, first).status_code == 400  # one per role
    not_a_work = f"/api/works/{writer.pk}/credits"
    assert client_public.get(not_a_work).json() == NOT_FOUND


@pytest.mark.django_db
def test_hidden_ends_look_missing_in_public_mode(client_public: Client) -> None:
    story = make_fiction("Truyện")
    secret = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE, nsfw=True)
    hidden_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    hidden = services.add_credit(
        story.pk, mode=PRIVATE, person_id=secret.pk, role=CreditRole.AUTHOR
    )
    assert client_public.get(f"/api/works/{story.pk}/credits").json() == []
    assert client_public.get(f"/api/works/{hidden_story.pk}/credits").status_code == 404
    assert client_public.get(f"/api/people/{secret.pk}/works").status_code == 404
    assert send(client_public, "patch", f"/api/credits/{hidden.pk}", {"position": 2}).json() == (
        NOT_FOUND
    )
    assert client_public.delete(f"/api/credits/{hidden.pk}").status_code == 404
    add = send(client_public, "post", f"/api/works/{story.pk}/credits", {
        "person": str(secret.pk), "role": "author",
    })  # fmt: skip
    assert (add.status_code, add.json()) == (404, NOT_FOUND)
    assert client_public.get(f"/api/fiction?person={secret.pk}").json()["items"] == []


@pytest.mark.django_db
def test_a_film_adapted_from_a_story(client_public: Client) -> None:
    story, movie = make_fiction("Truyện gốc"), make_film("Phim")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    path = f"/api/film/{movie.pk}"
    services_film_adapt(movie.pk, hidden.pk)
    refused = send(client_public, "patch", path, {"adapted_from": str(story.pk)})
    assert (refused.status_code, refused.json()) == (
        400,
        {"detail": "Ô này đang gắn với một mục NSFW. Nhập PIN rồi mở lại trang này để đổi."},
    )  # fmt: skip
    services_film_adapt(movie.pk, None)
    assert send(client_public, "patch", path, {"adapted_from": str(story.pk)}).status_code == 200
    shown = client_public.get(path).json()
    assert shown["adapted_from"] == {"id": str(story.pk), "name": "Truyện gốc"}
    assert [f["id"] for f in client_public.get("/api/film?adapted=true").json()["items"]] == [
        str(movie.pk)
    ]
    from_story = client_public.get(f"/api/film?source={story.pk}").json()["items"]
    assert [f["id"] for f in from_story] == [str(movie.pk)]
    services_film_adapt(movie.pk, hidden.pk)
    assert client_public.get(path).json()["adapted_from"] is None
    assert client_public.get("/api/film?adapted=true").json()["items"] == []
    assert client_public.get(f"/api/film?source={hidden.pk}").json()["items"] == []


def services_film_adapt(film_id: UUID, story_id: UUID | None) -> None:
    film.update_film(film_id, mode=PRIVATE, now=T0, changes={"adapted_from": story_id})
