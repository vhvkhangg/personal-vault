"""Films and episodes over HTTP (docs/modules/film.md → Reads, API, admin)."""

import json
from itertools import product
from typing import Any

import pytest
from django.test import Client

from apps.film import services
from apps.film.models import (
    DUPLICATE_EPISODE_MESSAGE,
    EPISODE_NOTE_NEEDS_MARK_MESSAGE,
    Episode,
    Film,
)
from apps.film.tests.factories import make_film
from apps.vault import services as vault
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


FILM_FIELDS = {
    "id",
    "kind",
    "name",
    "rating",
    "favorite",
    "nsfw",
    "format",
    "style",
    "adapted_from",
    "episode_count",
    "season_count",
    "country",
    "original_language",
    "year",
    "release_status",
    "status",
    "review",
    "summary",
    "ideas",
}
EPISODE_FIELDS = {"id", "season", "number", "title", "marked", "note", "summary"}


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
    assert set(body) == FILM_FIELDS
    assert (body["name"], body["format"], body["style"]) == ("Phim thử", "series", "animation")
    assert (body["episode_count"], body["season_count"]) == (0, 0)
    assert (body["country"], body["adapted_from"]) == (str(japan.pk), None)
    film_id = body["id"]
    detail = client_public.get(f"/api/film/{film_id}").json()
    assert set(detail) == FILM_FIELDS
    assert detail["status"] == "in_progress"
    listed = client_public.get("/api/film?style=animation&format=series").json()["items"]
    assert [item["id"] for item in listed] == [film_id]
    assert set(listed[0]) == FILM_FIELDS
    assert client_public.get("/api/film?style=live_action").json()["count"] == 0
    changed = send(
        client_public,
        "patch",
        f"/api/film/{film_id}",
        {"review": "Kết hơi vội", "summary": "Tóm tắt cả phim.", "ideas": "Cú ngoặt cuối phim."},
    )
    assert changed.status_code == 200
    assert set(changed.json()) == FILM_FIELDS
    assert (changed.json()["review"], changed.json()["summary"], changed.json()["ideas"]) == (
        "Kết hơi vội",
        "Tóm tắt cả phim.",
        "Cú ngoặt cuối phim.",
    )
    assert (
        send(client_public, "patch", f"/api/film/{film_id}", {"summary": None}).status_code == 400
    )
    assert send(client_public, "patch", f"/api/film/{film_id}", {"ideas": None}).status_code == 400


@pytest.mark.django_db
def test_bad_input_and_removed_progress_are_refused(client_public: Client) -> None:
    base = {"names": [{"text": "Phim", "language": "vi"}], "format": "movie"}
    assert send(client_public, "post", "/api/film", {**base, "style": "puppet"}).status_code == 422
    for body in (
        {**base, "style": "other", "progress": "S1E1"},
        {**base, "style": "other", "review": "Hay", "progress": "S1E1"},
    ):
        assert send(client_public, "post", "/api/film", body).status_code == 422
    no_name = {**base, "names": [], "style": "other"}
    assert send(client_public, "post", "/api/film", no_name).status_code == 400
    assert not Film.objects.exists()

    film = make_film("Phim giữ nguyên")
    rev = film.rev
    for patch_body in (
        {"progress": "S1E1"},
        {"review": "Không được ghi", "progress": "S1E1"},
    ):
        assert send(client_public, "patch", f"/api/film/{film.pk}", patch_body).status_code == 422
    film.refresh_from_db()
    assert (film.review, film.rev) == ("", rev)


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
    assert all(set(e) == EPISODE_FIELDS for e in added.json())
    assert send(client_public, "post", base, {"season": 1, "first": 4, "last": 2}).status_code == (
        400
    )
    for bad_range in (
        {"season": 0, "first": 1, "last": 2},
        {"season": 1, "first": 0, "last": 2},
        {"season": 1, "first": 1, "last": 501},
    ):
        assert send(client_public, "post", base, bad_range).status_code == 400
    for bad_add_type in (
        {"season": "1", "first": 1, "last": 2},
        {"season": True, "first": 1, "last": 2},
        {"season": None, "first": 1, "last": 2},
        {"first": "1", "last": 2},
        {"first": 1, "last": True},
    ):
        assert send(client_public, "post", base, bad_add_type).status_code == 422

    # Removed endpoint and removed watched keys on add and patch.
    up_to = send(client_public, "post", f"{base}/watched-up-to", {"season": 1, "number": 2})
    assert up_to.status_code in (404, 405)
    for bad_add in (
        {"watched": True},
        {"season": 1, "first": 4, "last": 5, "watched": True},
    ):
        assert send(client_public, "post", base, bad_add).status_code == 422
    assert Episode.objects.filter(film=film).count() == 3

    listed = client_public.get(base).json()
    assert listed["count"] == 3
    last = listed["items"][-1]
    assert set(last) == EPISODE_FIELDS
    assert (last["marked"], last["note"], last["summary"]) == (False, "", "")

    rev_before = Film.objects.get(pk=film.pk).rev
    for bad_patch in (
        {"watched": True},
        {"title": "Không được ghi", "watched": True},
        {"watched_on": "2026-05-01"},
        {"season": "2"},
        {"season": True},
        {"number": "2"},
        {"number": 1.5},
        {"marked": "yes"},
        {"marked": 1},
        {"title": 123},
        {"note": 123},
        {"summary": 123},
    ):
        assert send(
            client_public, "patch", f"/api/episodes/{last['id']}", bad_patch
        ).status_code == (422)
    assert (Episode.objects.get(pk=last["id"]).title, Film.objects.get(pk=film.pk).rev) == (
        "",
        rev_before,
    )

    # Nulls and refused values on PATCH -> 400.
    for field in ("season", "number", "title", "marked", "note", "summary"):
        res = send(client_public, "patch", f"/api/episodes/{last['id']}", {field: None})
        assert res.status_code == 400, (field, res.status_code, res.content)
    for refused in (
        {"season": 0},
        {"number": 0},
        {"season": 32768},
        {"number": 1},  # duplicate in season 1
        {"marked": False, "note": "Có ghi chú"},
    ):
        res = send(client_public, "patch", f"/api/episodes/{last['id']}", refused)
        assert res.status_code == 400, (refused, res.status_code, res.content)

    dup_res = send(client_public, "patch", f"/api/episodes/{last['id']}", {"number": 1})
    assert (dup_res.status_code, dup_res.json()) == (400, {"detail": DUPLICATE_EPISODE_MESSAGE})

    too_long = send(client_public, "patch", f"/api/episodes/{last['id']}", {"title": "a" * 201})
    assert (too_long.status_code, too_long.json()) == (
        400,
        {"detail": vault.PartTitleTooLong.public_message},
    )

    patched = send(
        client_public,
        "patch",
        f"/api/episodes/{last['id']}",
        {
            "season": 2,
            "number": 1,
            "title": "Kết",
            "note": "Đoạn cuối",
            "summary": "Tóm tắt kết",
        },
    )
    assert patched.status_code == 200
    assert set(patched.json()) == EPISODE_FIELDS
    assert patched.json() == {
        "id": last["id"],
        "season": 2,
        "number": 1,
        "title": "Kết",
        "marked": True,
        "note": "Đoạn cuối",
        "summary": "Tóm tắt kết",
    }

    unmark_err = send(client_public, "patch", f"/api/episodes/{last['id']}", {"marked": False})
    assert (unmark_err.status_code, unmark_err.json()) == (
        400,
        {"detail": EPISODE_NOTE_NEEDS_MARK_MESSAGE},
    )

    assert client_public.delete(f"/api/episodes/{last['id']}").status_code == 204
    assert client_public.get(f"/api/film/{film.pk}").json()["episode_count"] == 2


@pytest.mark.django_db
def test_hidden_films_and_their_episodes_answer_like_missing_ones(client_public: Client) -> None:
    hidden = make_film("Riêng CANARY-PRIVATE", nsfw=True)
    services.add_episodes(hidden.pk, mode=PrivacyMode.PRIVATE, season=1, first=1, last=1)
    episode = Episode.objects.get()
    for path_id in (hidden.pk, new_id()):
        base = f"/api/film/{path_id}"
        assert client_public.get(base).status_code == 404
        patched = send(client_public, "patch", base, {"review": "Lộ"})
        assert (patched.status_code, patched.json()) == (404, NOT_FOUND)
        assert client_public.get(f"{base}/episodes").status_code == 404
        response = send(client_public, "post", f"{base}/episodes", {"first": 2, "last": 3})
        assert (response.status_code, response.json()) == (404, NOT_FOUND)
    for episode_id in (episode.pk, new_id()):
        path = f"/api/episodes/{episode_id}"
        ep_patch = send(client_public, "patch", path, {"title": "Lộ"})
        assert (ep_patch.status_code, ep_patch.json()) == (404, NOT_FOUND)
        assert client_public.delete(path).status_code == 404
    hidden.refresh_from_db()
    episode.refresh_from_db()
    assert (hidden.review, episode.title, Episode.objects.filter(film=hidden).count()) == (
        "",
        "",
        1,
    )


@pytest.mark.django_db
def test_a_trashed_film_answers_like_a_missing_one(client_public: Client) -> None:
    film = make_film()
    [episode] = services.add_episodes(film.pk, mode=PrivacyMode.PRIVATE, season=1, first=1, last=1)
    assert client_public.post(f"/api/entries/{film.pk}/trash").status_code == 200
    assert client_public.get(f"/api/film/{film.pk}").status_code == 404
    assert send(client_public, "patch", f"/api/film/{film.pk}", {"review": "Đổi"}).status_code == (
        404
    )
    assert client_public.get(f"/api/film/{film.pk}/episodes").status_code == 404
    assert (
        send(
            client_public, "post", f"/api/film/{film.pk}/episodes", {"first": 2, "last": 3}
        ).status_code
        == 404
    )
    assert (
        send(client_public, "patch", f"/api/episodes/{episode.pk}", {"title": "Đổi"}).status_code
        == 404
    )
    assert client_public.delete(f"/api/episodes/{episode.pk}").status_code == 404
    assert client_public.get("/api/film").json()["count"] == 0
    film.refresh_from_db()
    episode.refresh_from_db()
    assert (film.review, episode.title, Episode.objects.filter(film=film).count()) == ("", "", 1)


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


@pytest.mark.django_db
def test_episode_api_collapses_title_whitespace_and_normalises_line_endings(
    client_public: Client,
) -> None:
    film = make_film("Phim API chuẩn hóa")
    [ep] = services.add_episodes(film.pk, mode=PrivacyMode.PRIVATE, season=1, first=1, last=1)
    patched = send(
        client_public,
        "patch",
        f"/api/episodes/{ep.pk}",
        {
            "title": "  Một\nHai\t\tBa   Bốn  ",
            "note": "a\r\nb\rc",
            "summary": "x\r\ny\rz",
        },
    )
    assert patched.status_code == 200
    assert (patched.json()["title"], patched.json()["note"], patched.json()["summary"]) == (
        "Một Hai Ba Bốn",
        "a\nb\nc",
        "x\ny\nz",
    )

    ok_200 = send(
        client_public,
        "patch",
        f"/api/episodes/{ep.pk}",
        {"title": ("a" * 198) + "   \n\t  b"},
    )
    assert ok_200.status_code == 200
    assert ok_200.json()["title"] == ("a" * 198) + " b"

    too_long = send(
        client_public,
        "patch",
        f"/api/episodes/{ep.pk}",
        {"title": ("a" * 199) + "   \n\t  b"},
    )
    assert too_long.status_code == 400
