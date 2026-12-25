"""Films and episodes over HTTP (docs/modules/film.md → Reads, API, admin)."""

import json
from itertools import product
from typing import Any

import pytest
from django.test import Client

from apps.film import services
from apps.film.models import Episode, Film
from apps.film.tests.factories import T0, make_film
from apps.vault.models import Country, SyncChange
from apps.vault.selectors import NotFoundError
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

NOT_FOUND = {"detail": NotFoundError.public_message}


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any]) -> Any:
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_create_read_list_and_change(client_public: Client) -> None:
    japan = Country.objects.get(code="JP")
    created = send(client_public, "post", "/api/film", {
        "names": [{"text": "Phim thử", "language": "vi"}],
        "format": "series",
        "style": "animation",
        "country": str(japan.pk),
        "status": "in_progress",
    })  # fmt: skip
    assert created.status_code == 201
    body = created.json()
    assert (body["name"], body["format"], body["style"]) == ("Phim thử", "series", "animation")
    assert (body["episode_count"], body["season_count"], body["watched_count"]) == (0, 0, 0)
    assert (body["country"], body["adapted_from"]) == (str(japan.pk), None)
    film_id = body["id"]
    assert client_public.get(f"/api/film/{film_id}").json()["status"] == "in_progress"
    listed = client_public.get("/api/film?style=animation&format=series").json()["items"]
    assert [item["id"] for item in listed] == [film_id]
    assert client_public.get("/api/film?style=live_action").json()["count"] == 0
    changed = send(client_public, "patch", f"/api/film/{film_id}", {"progress": "S1E3"})
    assert changed.status_code == 200
    assert changed.json()["progress"] == "S1E3"


@pytest.mark.django_db
def test_bad_input_is_refused(client_public: Client) -> None:
    base = {"names": [{"text": "Phim", "language": "vi"}], "format": "movie"}
    assert send(client_public, "post", "/api/film", {**base, "style": "puppet"}).status_code == 422
    too_long = {**base, "style": "other", "progress": "x" * 51}
    assert send(client_public, "post", "/api/film", too_long).status_code == 400
    no_name = {**base, "names": [], "style": "other"}
    assert send(client_public, "post", "/api/film", no_name).status_code == 400
    assert not Film.objects.exists()


@pytest.mark.django_db
def test_public_mode_cannot_add_an_nsfw_film(client_public: Client) -> None:
    body = {
        "names": [{"text": "Riêng", "language": "vi"}],
        "format": "movie",
        "style": "other",
    }
    response = send(client_public, "post", "/api/nsfw/film", body)
    assert response.status_code == 403
    assert "Riêng" not in response.content.decode()
    assert not Film.objects.exists()


@pytest.mark.django_db
def test_the_episode_list_over_http(client_public: Client) -> None:
    film = make_film()
    base = f"/api/film/{film.pk}/episodes"
    added = send(client_public, "post", base, {"season": 1, "first": 1, "last": 3})
    assert added.status_code == 201
    assert [(e["season"], e["number"]) for e in added.json()] == [(1, 1), (1, 2), (1, 3)]
    assert send(client_public, "post", base, {"season": 1, "first": 4, "last": 2}).status_code == (
        400
    )
    up_to = send(client_public, "post", f"{base}/watched-up-to", {"season": 1, "number": 2})
    assert up_to.status_code == 200
    assert (up_to.json()["episode_count"], up_to.json()["watched_count"]) == (3, 2)
    listed = client_public.get(base).json()
    assert listed["count"] == 3
    last = listed["items"][-1]
    assert last["watched"] is False
    patched = send(
        client_public,
        "patch",
        f"/api/episodes/{last['id']}",
        {"title": "Kết", "watched": True, "watched_on": "2026-05-01"},
    )
    assert patched.status_code == 200
    assert (patched.json()["title"], patched.json()["watched_on"]) == ("Kết", "2026-05-01")
    assert client_public.delete(f"/api/episodes/{last['id']}").status_code == 204
    assert client_public.get(f"/api/film/{film.pk}").json()["episode_count"] == 2


@pytest.mark.django_db
def test_unknown_watch_date_over_http(client_public: Client) -> None:
    film = make_film()
    base = f"/api/film/{film.pk}/episodes"
    added = send(client_public, "post", base, {"season": 1, "first": 1, "last": 5}).json()

    undated = send(
        client_public,
        "patch",
        f"/api/episodes/{added[0]['id']}",
        {"watched": True, "watched_on": None},
    )
    assert undated.status_code == 200
    assert (undated.json()["watched"], undated.json()["watched_on"]) == (True, None)

    ticked = send(client_public, "patch", f"/api/episodes/{added[1]['id']}", {"watched": True})
    assert ticked.status_code == 200
    assert ticked.json()["watched"] is True
    assert ticked.json()["watched_on"] is not None

    # Watched-up-to without a date leaves newly marked episode 3 undated; then with a date
    # marks episode 4 with that date while keeping earlier episodes as they were.
    up_to_undated = send(client_public, "post", f"{base}/watched-up-to", {"season": 1, "number": 3})
    assert up_to_undated.status_code == 200
    up_to_dated = send(
        client_public,
        "post",
        f"{base}/watched-up-to",
        {"season": 1, "number": 4, "watched_on": "2026-12-20"},
    )
    assert up_to_dated.status_code == 200

    items = client_public.get(base).json()["items"]
    assert [(e["number"], e["watched"], e["watched_on"]) for e in items] == [
        (1, True, None),
        (2, True, ticked.json()["watched_on"]),
        (3, True, None),
        (4, True, "2026-12-20"),
        (5, False, None),
    ]

    bad_date = send(
        client_public,
        "post",
        f"{base}/watched-up-to",
        {"season": 1, "number": 5, "watched_on": "khong-phai-ngay"},
    )
    assert bad_date.status_code == 422


@pytest.mark.django_db
def test_hidden_films_and_their_episodes_answer_like_missing_ones(client_public: Client) -> None:
    hidden = make_film("Riêng CANARY-PRIVATE", nsfw=True)
    services.add_episodes(hidden.pk, mode=PrivacyMode.PRIVATE, now=T0, season=1, first=1, last=1)
    episode = Episode.objects.get()
    for path_id in (hidden.pk, new_id()):
        base = f"/api/film/{path_id}"
        assert client_public.get(base).status_code == 404
        assert send(client_public, "patch", base, {"progress": "1"}).json() == NOT_FOUND
        assert client_public.get(f"{base}/episodes").status_code == 404
        response = send(client_public, "post", f"{base}/episodes", {"first": 2, "last": 3})
        assert response.json() == NOT_FOUND
        up_to = send(client_public, "post", f"{base}/episodes/watched-up-to", {"number": 1})
        assert up_to.status_code == 404
    for episode_id in (episode.pk, new_id()):
        path = f"/api/episodes/{episode_id}"
        assert send(client_public, "patch", path, {"watched": True}).json() == NOT_FOUND
        assert client_public.delete(path).status_code == 404
    episode.refresh_from_db()
    assert episode.watched is False


@pytest.mark.django_db
def test_a_trashed_film_answers_like_a_missing_one(client_public: Client) -> None:
    film = make_film()
    assert client_public.post(f"/api/entries/{film.pk}/trash").status_code == 200
    assert client_public.get(f"/api/film/{film.pk}").status_code == 404
    assert client_public.get(f"/api/film/{film.pk}/episodes").status_code == 404
    assert client_public.get("/api/film").json()["count"] == 0


@pytest.mark.django_db
def test_the_section_creates_an_nsfw_film_and_refuses_unknown_keys(client_public: Client) -> None:
    base = {
        "names": [{"text": "Phim CANARY-PRIVATE", "language": "vi"}],
        "format": "movie",
        "style": "other",
    }
    for key in ("nsfw", "nsfww"):  # the path says the mark, the body cannot
        assert send(client_public, "post", "/api/film", {**base, key: True}).status_code == 422
    unlock(client_public)
    for path, key in product(("/api/film", "/api/nsfw/film"), ("nsfw", "nsfww")):
        assert send(client_public, "post", path, {**base, key: True}).status_code == 422
    assert not Film.objects.exists()

    created = send(client_public, "post", "/api/nsfw/film", base)
    assert created.status_code == 201
    film_id = created.json()["id"]
    assert created.json()["nsfw"] is True
    film = Film.objects.get(pk=film_id)
    assert film.nsfw is True
    assert SyncChange.objects.filter(entity_id=film.pk).count() == 2
    assert client_public.post("/api/privacy/lock").status_code == 204
    assert client_public.get(f"/api/film/{film_id}").status_code == 404
