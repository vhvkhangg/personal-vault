"""Stories over HTTP (docs/modules/fiction.md → API)."""

import json
from itertools import product
from typing import Any

import pytest
from django.test import Client

from apps.fiction.models import Fiction
from apps.fiction.tests.factories import make_fiction
from apps.vault.models import Country, SyncChange
from apps.vault.selectors import NotFoundError
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any]) -> Any:
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_create_read_list_and_change(client_public: Client) -> None:
    korea = Country.objects.get(code="KR")
    created = send(client_public, "post", "/api/fiction", {
        "names": [{"text": "Truyện thử", "language": "vi"}],
        "format": "comic",
        "chapter_count": 120,
        "country": str(korea.pk),
        "status": "in_progress",
        "progress": {"volume": None, "kind": "chapter", "number": 1},
    })  # fmt: skip
    assert created.status_code == 201
    body = created.json()
    assert (body["name"], body["format"], body["chapter_count"], body["progress_text"]) == (
        "Truyện thử",
        "comic",
        120,
        "Chương 1",
    )
    assert body["progress"] == {"volume": None, "kind": "chapter", "number": 1}
    assert body["country"] == str(korea.pk)
    story_id = body["id"]
    assert client_public.get(f"/api/fiction/{story_id}").json()["progress_text"] == "Chương 1"
    assert client_public.get(f"/api/fiction/{story_id}").json()["status"] == "in_progress"
    assert [
        item["id"] for item in client_public.get("/api/fiction?format=comic").json()["items"]
    ] == [story_id]
    changed = send(
        client_public,
        "patch",
        f"/api/fiction/{story_id}",
        {
            "progress": {"kind": "chapter", "number": 3},
            "summary": "Tóm tắt cả truyện.",
            "ideas": "Cách dựng thế giới.",
        },
    )
    assert changed.status_code == 200
    assert changed.json()["progress_text"] == "Chương 3"
    assert changed.json()["summary"] == "Tóm tắt cả truyện."
    assert changed.json()["ideas"] == "Cách dựng thế giới."
    assert (
        send(client_public, "patch", f"/api/fiction/{story_id}", {"summary": None}).status_code
        == 400
    )
    assert (
        send(client_public, "patch", f"/api/fiction/{story_id}", {"ideas": None}).status_code == 400
    )


@pytest.mark.django_db
def test_bad_input_is_refused(client_public: Client) -> None:
    bad = {"names": [{"text": "Truyện", "language": "vi"}], "format": "manga"}
    assert send(client_public, "post", "/api/fiction", bad).status_code == 422
    no_name = {"names": [], "format": "text"}
    assert send(client_public, "post", "/api/fiction", no_name).status_code == 400
    assert not Fiction.objects.exists()

    story = make_fiction("Truyện sửa định dạng")
    null_format = send(client_public, "patch", f"/api/fiction/{story.pk}", {"format": None})
    assert null_format.status_code == 400
    assert null_format.json() == {"detail": "Định dạng truyện không có trong danh sách."}


@pytest.mark.django_db
def test_public_mode_cannot_add_an_nsfw_story(client_public: Client) -> None:
    body = {"names": [{"text": "Riêng", "language": "vi"}], "format": "text"}
    response = send(client_public, "post", "/api/nsfw/fiction", body)
    assert response.status_code == 403
    assert "Riêng" not in response.content.decode()
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_hidden_stories_answer_like_missing_ones(client_public: Client) -> None:
    hidden = make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    for path_id in (hidden.pk, new_id()):
        assert client_public.get(f"/api/fiction/{path_id}").status_code == 404
        response = send(
            client_public,
            "patch",
            f"/api/fiction/{path_id}",
            {"progress": {"kind": "chapter", "number": 1}},
        )
        assert response.status_code == 404
        assert response.json() == {"detail": NotFoundError.public_message}


@pytest.mark.django_db
def test_a_trashed_story_answers_like_a_missing_one(client_public: Client) -> None:
    story = make_fiction()
    assert client_public.post(f"/api/entries/{story.pk}/trash").status_code == 200
    assert client_public.get(f"/api/fiction/{story.pk}").status_code == 404
    assert (
        send(
            client_public,
            "patch",
            f"/api/fiction/{story.pk}",
            {"progress": {"kind": "chapter", "number": 1}},
        ).status_code
        == 404
    )
    assert client_public.get("/api/fiction").json()["count"] == 0


@pytest.mark.django_db
def test_the_section_creates_an_nsfw_story_and_refuses_unknown_keys(client_public: Client) -> None:
    base = {"names": [{"text": "Truyện CANARY-PRIVATE", "language": "vi"}], "format": "text"}
    for key in ("nsfw", "nsfww"):  # the path says the mark, the body cannot
        assert send(client_public, "post", "/api/fiction", {**base, key: True}).status_code == 422
    unlock(client_public)
    for path, key in product(("/api/fiction", "/api/nsfw/fiction"), ("nsfw", "nsfww")):
        assert send(client_public, "post", path, {**base, key: True}).status_code == 422
    assert not Fiction.objects.exists()

    created = send(client_public, "post", "/api/nsfw/fiction", base)
    assert created.status_code == 201
    story_id = created.json()["id"]
    assert created.json()["nsfw"] is True
    story = Fiction.objects.get(pk=story_id)
    assert story.nsfw is True
    assert SyncChange.objects.filter(entity_id=story.pk).count() == 2  # create + primary name only
    assert client_public.post("/api/privacy/lock").status_code == 204
    assert client_public.get(f"/api/fiction/{story_id}").status_code == 404


@pytest.mark.django_db
def test_old_run_api_addresses_answer_404_with_and_without_pin(client_public: Client) -> None:
    story = make_fiction("Truyện không lần đọc")
    for path, method, body in (
        (f"/api/entries/{story.pk}/runs", "get", None),
        (f"/api/entries/{story.pk}/runs", "post", {"status": "done"}),
    ):
        response = (
            getattr(client_public, method)(path)
            if body is None
            else send(client_public, method, path, body)
        )
        assert response.status_code == 404, (method, path)

    unlock(client_public)
    for prefix in ("/api", "/api/nsfw"):
        for path, method, body in (
            (f"{prefix}/entries/{story.pk}/runs", "get", None),
            (f"{prefix}/entries/{story.pk}/runs", "post", {"status": "done"}),
        ):
            response = (
                getattr(client_public, method)(path)
                if body is None
                else send(client_public, method, path, body)
            )
            assert response.status_code == 404, (method, path)

    schema = client_public.get("/api/openapi.json")
    assert schema.status_code == 200
    assert not [path for path in schema.json()["paths"] if "/runs" in path]
