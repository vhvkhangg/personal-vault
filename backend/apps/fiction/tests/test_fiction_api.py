"""Stories over HTTP (docs/modules/fiction.md → API)."""

import json
from typing import Any

import pytest
from django.test import Client

from apps.fiction.models import Fiction
from apps.fiction.tests.factories import make_fiction
from apps.vault.models import Country, SyncChange
from apps.vault.selectors import NotFoundError
from apps.vault.services import PublicModeCanOnlyHide
from shared.ids import new_id
from shared.privacy import Sensitivity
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
    })  # fmt: skip
    assert created.status_code == 201
    body = created.json()
    assert (body["name"], body["format"], body["chapter_count"]) == ("Truyện thử", "comic", 120)
    assert body["country"] == str(korea.pk)
    story_id = body["id"]
    assert client_public.get(f"/api/fiction/{story_id}").json()["status"] == "in_progress"
    assert [
        item["id"] for item in client_public.get("/api/fiction?format=comic").json()["items"]
    ] == [story_id]
    changed = send(client_public, "patch", f"/api/fiction/{story_id}", {"progress": "Chương 3"})
    assert changed.status_code == 200
    assert changed.json()["progress"] == "Chương 3"


@pytest.mark.django_db
def test_bad_input_is_refused(client_public: Client) -> None:
    bad = {"names": [{"text": "Truyện", "language": "vi"}], "format": "manga"}
    assert send(client_public, "post", "/api/fiction", bad).status_code == 422
    no_name = {"names": [], "format": "text"}
    assert send(client_public, "post", "/api/fiction", no_name).status_code == 400
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_public_mode_cannot_add_a_private_story(client_public: Client) -> None:
    body = {"names": [{"text": "Riêng", "language": "vi"}], "format": "text", "nsfw": True}
    response = send(client_public, "post", "/api/fiction", body)
    assert response.status_code == 400
    assert "Riêng" not in response.content.decode()
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_hidden_stories_answer_like_missing_ones(client_public: Client) -> None:
    hidden = make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    for path_id in (hidden.pk, new_id()):
        assert client_public.get(f"/api/fiction/{path_id}").status_code == 404
        response = send(client_public, "patch", f"/api/fiction/{path_id}", {"progress": "1"})
        assert response.status_code == 404
        assert response.json() == {"detail": NotFoundError.public_message}


@pytest.mark.django_db
def test_a_trashed_story_answers_like_a_missing_one(client_public: Client) -> None:
    story = make_fiction()
    assert client_public.post(f"/api/entries/{story.pk}/trash").status_code == 200
    assert client_public.get(f"/api/fiction/{story.pk}").status_code == 404
    assert (
        send(client_public, "patch", f"/api/fiction/{story.pk}", {"progress": "1"}).status_code
        == 404
    )
    assert client_public.get("/api/fiction").json()["count"] == 0


@pytest.mark.django_db
def test_create_accepts_sensitivity_override_and_refuses_unknown_keys(
    client_public: Client,
) -> None:
    base = {"names": [{"text": "Truyện CANARY-PRIVATE", "language": "vi"}], "format": "text"}
    pin = send(client_public, "post", "/api/fiction", {**base, "sensitivity_override": "PUBLIC"})
    assert (pin.status_code, pin.json()) == (400, {"detail": PublicModeCanOnlyHide.public_message})
    typo = send(client_public, "post", "/api/fiction", {**base, "sensitivity_overide": "PRIVATE"})
    assert typo.status_code == 422
    assert not Fiction.objects.exists()

    unlock(client_public)
    typo_priv = send(
        client_public, "post", "/api/fiction", {**base, "sensitivity_overide": "PRIVATE"}
    )
    assert typo_priv.status_code == 422
    assert not Fiction.objects.exists()

    created = send(
        client_public, "post", "/api/fiction", {**base, "sensitivity_override": "PRIVATE"}
    )
    assert created.status_code == 201
    story_id = created.json()["id"]
    assert created.json()["sensitivity"] == "PRIVATE"
    story = Fiction.objects.get(pk=story_id)
    assert story.sensitivity_override == Sensitivity.PRIVATE
    assert SyncChange.objects.filter(entity_id=story.pk).count() == 2  # create + primary name only
    assert client_public.post("/api/privacy/lock").status_code == 204
    assert client_public.get(f"/api/fiction/{story_id}").status_code == 404
