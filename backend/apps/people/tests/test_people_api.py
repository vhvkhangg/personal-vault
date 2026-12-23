"""People and relationships over HTTP (docs/modules/people.md → API)."""

import json
from itertools import product
from typing import Any

import pytest
from django.test import Client

from apps.people.models import Person, PersonRole
from apps.people.tests.factories import link, make_person
from apps.vault.models import Country, SyncChange
from apps.vault.selectors import NSFW_EXACT_MESSAGE, NotFoundError
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

NOT_FOUND = {"detail": NotFoundError.public_message}


@pytest.fixture
def client_public() -> Client:
    return make_owner_client()


def send(client: Client, method: str, path: str, body: dict[str, Any]) -> Any:
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_create_read_list_and_change(client_public: Client) -> None:
    korea = Country.objects.get(code="KR")
    created = send(client_public, "post", "/api/people", {
        "names": [{"text": "Idol thử", "language": "vi"}],
        "role": "public_figure",
        "country": str(korea.pk),
        "gender": "female",
        "birth_month": 2,
        "birth_day": 14,
        "height_cm": 165,
        "weight_kg": 48,
    })  # fmt: skip
    assert created.status_code == 201
    body = created.json()
    assert (body["name"], body["role"], body["gender"]) == ("Idol thử", "public_figure", "female")
    assert (body["birth_year"], body["birth_month"], body["birth_day"]) == (None, 2, 14)
    assert (body["height_cm"], body["weight_kg"], body["country"]) == (165, 48, str(korea.pk))
    person_id = body["id"]
    assert client_public.get(f"/api/people/{person_id}").json()["role"] == "public_figure"
    listed = client_public.get("/api/people?role=public_figure").json()["items"]
    assert [item["id"] for item in listed] == [person_id]
    changed = send(client_public, "patch", f"/api/people/{person_id}", {"note": "Ca sĩ"})
    assert (changed.status_code, changed.json()["note"]) == (200, "Ca sĩ")


@pytest.mark.django_db
def test_bad_input_is_refused(client_public: Client) -> None:
    base = {"names": [{"text": "Người", "language": "vi"}], "role": "creator"}
    assert send(client_public, "post", "/api/people", {**base, "role": "robot"}).status_code == 422
    birthday = {**base, "birth_month": 4, "birth_day": 31}
    assert send(client_public, "post", "/api/people", birthday).status_code == 400
    assert not Person.objects.exists()


@pytest.mark.parametrize("role", ["acquaintance", "me"])
@pytest.mark.django_db
def test_an_acquaintance_and_me_are_kept_without_the_pin(client_public: Client, role: str) -> None:
    body = {"names": [{"text": "Người mẫu", "language": "vi"}], "role": role, "note": "Ghi chú"}
    created = send(client_public, "post", "/api/people", body)
    assert created.status_code == 201
    path = f"/api/people/{created.json()['id']}"
    shown = client_public.get(path).json()
    assert (shown["name"], shown["role"], shown["note"], shown["nsfw"]) == (
        "Người mẫu", role, "Ghi chú", False,
    )  # fmt: skip
    assert client_public.get("/api/people").json()["count"] == 1
    assert send(client_public, "patch", path, {"role": "creator"}).json()["role"] == "creator"


@pytest.mark.django_db
def test_a_second_me_beside_a_hidden_one_answers_only_the_fixed_text(client_public: Client) -> None:
    make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME, nsfw=True)
    writer = make_person("Nhà văn")
    body = {"names": [{"text": "Tôi", "language": "vi"}], "role": "me"}
    created = send(client_public, "post", "/api/people", body)
    changed = send(client_public, "patch", f"/api/people/{writer.pk}", {"role": "me"})
    for answer in (created, changed):
        assert (answer.status_code, answer.json()) == (400, {"detail": NSFW_EXACT_MESSAGE})
    writer.refresh_from_db()
    assert writer.role == PersonRole.CREATOR
    assert Person.objects.count() == 2


@pytest.mark.django_db
def test_relationships_over_http(client_public: Client) -> None:
    writer = make_person("Nhà văn")
    idol = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    base = f"/api/people/{writer.pk}/relationships"
    added = send(client_public, "post", base, {"other": str(idol.pk), "kind": "colleague"})
    assert added.status_code == 201
    body = added.json()
    assert (body["kind"], body["in_contact"]) == ("colleague", True)
    assert {p["name"] for p in body["people"]} == {"Nhà văn", "Idol"}
    again = send(client_public, "post", base, {"other": str(idol.pk), "kind": "colleague"})
    assert again.status_code == 400
    path = f"/api/relationships/{body['id']}"
    patched = send(client_public, "patch", path, {"in_contact": False})
    assert (patched.status_code, patched.json()["in_contact"]) == (200, False)
    assert client_public.get(f"{base}?in_contact=true").json() == []
    assert len(client_public.get(base).json()) == 1
    assert client_public.delete(path).status_code == 204
    assert client_public.get(base).json() == []


@pytest.mark.django_db
def test_hidden_people_and_their_links_answer_like_missing_ones(client_public: Client) -> None:
    writer = make_person("Nhà văn")
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE, nsfw=True)
    hidden_link = link(writer, friend, description="CANARY-PRIVATE")
    for person_id in (friend.pk, new_id()):
        assert client_public.get(f"/api/people/{person_id}").json() == NOT_FOUND
        assert send(client_public, "patch", f"/api/people/{person_id}", {"note": "x"}).json() == (
            NOT_FOUND
        )
        assert client_public.get(f"/api/people/{person_id}/relationships").status_code == 404
        other = {"other": str(person_id), "kind": "friend"}
        added = send(client_public, "post", f"/api/people/{writer.pk}/relationships", other)
        assert added.json() == NOT_FOUND
    for relationship_id in (hidden_link.pk, new_id()):
        path = f"/api/relationships/{relationship_id}"
        assert send(client_public, "patch", path, {"in_contact": False}).json() == NOT_FOUND
        assert client_public.delete(path).status_code == 404
    shown = client_public.get(f"/api/people/{writer.pk}/relationships")
    assert shown.json() == []
    assert "CANARY" not in shown.content.decode()


@pytest.mark.django_db
def test_a_trashed_person_answers_like_a_missing_one(client_public: Client) -> None:
    person = make_person()
    assert client_public.post(f"/api/entries/{person.pk}/trash").status_code == 200
    assert client_public.get(f"/api/people/{person.pk}").status_code == 404
    assert client_public.get("/api/people").json()["count"] == 0


@pytest.mark.django_db
def test_the_section_creates_an_nsfw_person_and_refuses_unknown_keys(client_public: Client) -> None:
    base = {"names": [{"text": "Người CANARY-PRIVATE", "language": "vi"}], "role": "creator"}
    for key in ("nsfw", "nfsw"):  # the path says the mark, the body cannot
        assert send(client_public, "post", "/api/people", {**base, key: True}).status_code == 422
    unlock(client_public)
    for path, key in product(("/api/people", "/api/nsfw/people"), ("nsfw", "nfsw")):
        assert send(client_public, "post", path, {**base, key: True}).status_code == 422
    assert not Person.objects.exists()

    created = send(client_public, "post", "/api/nsfw/people", base)
    assert created.status_code == 201
    person_id = created.json()["id"]
    assert created.json()["nsfw"] is True
    person = Person.objects.get(pk=person_id)
    assert person.nsfw
    assert SyncChange.objects.filter(entity_id=person.pk).count() == 2
    assert client_public.post("/api/privacy/lock").status_code == 204
    assert client_public.get(f"/api/people/{person_id}").status_code == 404
