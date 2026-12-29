"""People over HTTP (docs/modules/people.md → API)."""

import json
from itertools import product
from typing import Any

import pytest
from django.test import Client

from apps.people.models import Person, PersonRole
from apps.people.services import MeHasNoRelationship, PersonDetails
from apps.people.tests.factories import make_person
from apps.vault.models import Country, SyncChange
from apps.vault.selectors import NSFW_EXACT_MESSAGE, NotFoundError
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

NOT_FOUND = {"detail": NotFoundError.public_message}
EXPECTED_PERSON_FIELDS = {
    "id",
    "kind",
    "rating",
    "favorite",
    "nsfw",
    "name",
    "role",
    "relationships",
    "relationship_note",
    "lost_contact",
    "country",
    "gender",
    "birth_year",
    "birth_month",
    "birth_day",
    "note",
}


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
    })  # fmt: skip
    assert created.status_code == 201
    body = created.json()
    assert set(body) == EXPECTED_PERSON_FIELDS
    assert (body["name"], body["role"], body["gender"]) == ("Idol thử", "public_figure", "female")
    assert (body["relationships"], body["relationship_note"], body["lost_contact"]) == (
        ["stranger"], "", False,
    )  # fmt: skip
    assert (body["birth_year"], body["birth_month"], body["birth_day"]) == (None, 2, 14)
    assert body["country"] == str(korea.pk)
    person_id = body["id"]
    detail = client_public.get(f"/api/people/{person_id}").json()
    assert set(detail) == EXPECTED_PERSON_FIELDS
    assert detail["role"] == "public_figure"
    listed = client_public.get("/api/people?role=public_figure").json()["items"]
    assert [item["id"] for item in listed] == [person_id]
    assert set(listed[0]) == EXPECTED_PERSON_FIELDS
    changed = send(client_public, "patch", f"/api/people/{person_id}", {"note": "Ca sĩ"})
    assert (changed.status_code, changed.json()["note"]) == (200, "Ca sĩ")
    assert set(changed.json()) == EXPECTED_PERSON_FIELDS


@pytest.mark.django_db
def test_bad_input_is_refused_with_422_or_400_never_500(client_public: Client) -> None:
    base = {"names": [{"text": "Người", "language": "vi"}], "role": "creator"}
    for invalid in (
        {"role": "robot"},
        {"relationships": "friend"},
        {"relationships": ["enemy"]},
        {"lost_contact": "yes"},
        {"lost_contact": 1},
        {"relationship_note": 123},
    ):
        assert send(client_public, "post", "/api/people", {**base, **invalid}).status_code == 422
    for service_bad in (
        {"birth_month": 4, "birth_day": 31},
        {"relationship_note": "x" * 201},
    ):
        assert (
            send(client_public, "post", "/api/people", {**base, **service_bad}).status_code == 400
        )
    assert not Person.objects.exists()

    person = make_person("Hợp lệ")
    path = f"/api/people/{person.pk}"
    for invalid in (
        {"relationships": "friend"},
        {"relationships": ["enemy"]},
        {"lost_contact": "yes"},
        {"lost_contact": 1},
        {"relationship_note": 123},
    ):
        assert send(client_public, "patch", path, invalid).status_code == 422
    for bad_patch in (
        {"relationships": None},
        {"relationship_note": None},
        {"lost_contact": None},
        {"relationship_note": "x" * 201},
    ):
        assert send(client_public, "patch", path, bad_patch).status_code == 400


@pytest.mark.django_db
def test_walkthroughs_1_to_5_over_http(client_public: Client) -> None:
    # 1. A cousin: "stranger" + "family" stores only "family".
    cousin = send(client_public, "post", "/api/people", {
        "names": [{"text": "Nguyễn Văn A", "language": "vi"}],
        "role": "acquaintance",
        "relationships": ["stranger", "family"],
        "relationship_note": "anh họ",
    })  # fmt: skip
    assert cousin.status_code == 201
    assert (cousin.json()["relationships"], cousin.json()["relationship_note"]) == (
        ["family"], "anh họ",
    )  # fmt: skip

    # 2. Friend and colleague: found under either filter.
    b = send(client_public, "post", "/api/people", {
        "names": [{"text": "Trần Thị B", "language": "vi"}],
        "role": "acquaintance",
        "relationships": ["friend", "colleague"],
    })  # fmt: skip
    assert b.status_code == 201
    b_id = b.json()["id"]
    assert b.json()["relationships"] == ["friend", "colleague"]
    for kind in ("friend", "colleague"):
        items = client_public.get(f"/api/people?relationship={kind}").json()["items"]
        assert [item["id"] for item in items] == [b_id]

    # 3. Out of touch: filtered by friend + lost_contact=true.
    lost = send(client_public, "patch", f"/api/people/{b_id}", {"lost_contact": True})
    assert (lost.status_code, lost.json()["lost_contact"]) == (200, True)
    filtered = client_public.get("/api/people?relationship=friend&lost_contact=true").json()[
        "items"
    ]
    assert [item["id"] for item in filtered] == [b_id]

    # 4. An idol or an author: default is stranger.
    idol = send(client_public, "post", "/api/people", {
        "names": [{"text": "Tác giả C", "language": "vi"}],
        "role": "creator",
    })  # fmt: skip
    assert idol.status_code == 201
    assert idol.json()["relationships"] == ["stranger"]
    strangers = client_public.get("/api/people?relationship=stranger").json()["items"]
    assert [item["id"] for item in strangers] == [idol.json()["id"]]

    # 5. No longer a colleague, then unticks everything: stranger again.
    still_friend = send(
        client_public, "patch", f"/api/people/{b_id}", {"relationships": ["friend"]}
    )
    assert (still_friend.status_code, still_friend.json()["relationships"]) == (200, ["friend"])
    now_stranger = send(client_public, "patch", f"/api/people/{b_id}", {"relationships": []})
    assert (now_stranger.status_code, now_stranger.json()["relationships"]) == (200, ["stranger"])


@pytest.mark.parametrize("role", ["acquaintance", "me"])
@pytest.mark.django_db
def test_an_acquaintance_and_me_are_kept_without_the_pin(client_public: Client, role: str) -> None:
    body = {"names": [{"text": "Người mẫu", "language": "vi"}], "role": role, "note": "Ghi chú"}
    created = send(client_public, "post", "/api/people", body)
    assert created.status_code == 201
    path = f"/api/people/{created.json()['id']}"
    shown = client_public.get(path).json()
    expected_rels = [] if role == "me" else ["stranger"]
    assert (shown["name"], shown["role"], shown["note"], shown["nsfw"], shown["relationships"]) == (
        "Người mẫu", role, "Ghi chú", False, expected_rels,
    )  # fmt: skip
    assert client_public.get("/api/people").json()["count"] == 1
    if role == "me":
        assert client_public.get("/api/people?relationship=stranger").json()["count"] == 0
        refused = send(client_public, "patch", path, {"relationships": ["friend"]})
        assert (refused.status_code, refused.json()) == (
            400, {"detail": MeHasNoRelationship.public_message},
        )  # fmt: skip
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
def test_old_relationship_addresses_return_404(client_public: Client) -> None:
    writer = make_person("Nhà văn")
    other = make_person("Người khác")
    fake_id = new_id()
    assert client_public.get(f"/api/people/{writer.pk}/relationships").status_code == 404
    assert (
        send(
            client_public,
            "post",
            f"/api/people/{writer.pk}/relationships",
            {"other": str(other.pk), "kind": "friend"},
        ).status_code
        == 404
    )
    assert (
        send(
            client_public, "patch", f"/api/relationships/{fake_id}", {"in_contact": False}
        ).status_code
        == 404
    )
    assert client_public.delete(f"/api/relationships/{fake_id}").status_code == 404


@pytest.mark.django_db
def test_hidden_people_answer_like_missing_ones_for_reads_and_writes(client_public: Client) -> None:
    friend = make_person(
        "Bạn CANARY-PRIVATE",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(
            relationships=["friend"],
            relationship_note="mô tả CANARY-PRIVATE",
            lost_contact=True,
        ),
        nsfw=True,
    )
    for person_id in (friend.pk, new_id()):
        assert client_public.get(f"/api/people/{person_id}").json() == NOT_FOUND
        assert (
            send(
                client_public,
                "patch",
                f"/api/people/{person_id}",
                {"relationships": ["family"], "relationship_note": "x", "lost_contact": False},
            ).json()
            == NOT_FOUND
        )
    listed = client_public.get("/api/people?relationship=friend&lost_contact=true")
    assert listed.json()["items"] == []
    assert "CANARY" not in listed.content.decode()


@pytest.mark.django_db
def test_a_trashed_person_answers_like_a_missing_one(client_public: Client) -> None:
    person = make_person()
    assert client_public.post(f"/api/entries/{person.pk}/trash").status_code == 200
    assert client_public.get(f"/api/people/{person.pk}").status_code == 404
    assert client_public.get("/api/people").json()["count"] == 0


@pytest.mark.django_db
def test_the_section_creates_an_nsfw_person_and_refuses_unknown_keys(client_public: Client) -> None:
    base = {"names": [{"text": "Người CANARY-PRIVATE", "language": "vi"}], "role": "creator"}
    for key, value in (("nsfw", True), ("nfsw", True), ("height_cm", 170), ("weight_kg", 60)):
        assert send(client_public, "post", "/api/people", {**base, key: value}).status_code == 422
    unlock(client_public)
    for path, (key, value) in product(
        ("/api/people", "/api/nsfw/people"),
        (("nsfw", True), ("nfsw", True), ("height_cm", 170), ("weight_kg", 60)),
    ):
        assert send(client_public, "post", path, {**base, key: value}).status_code == 422
    assert not Person.objects.exists()

    created = send(client_public, "post", "/api/nsfw/people", base)
    assert created.status_code == 201
    person_id = created.json()["id"]
    assert created.json()["nsfw"] is True
    person = Person.objects.get(pk=person_id)
    assert person.nsfw
    assert SyncChange.objects.filter(entity_id=person.pk).count() == 2
    rev = person.rev
    for unknown in ({"unknown": 1}, {"height_cm": 170}, {"weight_kg": 60}):
        patched = send(client_public, "patch", f"/api/nsfw/people/{person_id}", unknown)
        assert patched.status_code == 200
        assert set(patched.json()) == EXPECTED_PERSON_FIELDS
    assert Person.objects.get(pk=person.pk).rev == rev
    assert client_public.post("/api/privacy/lock").status_code == 204
    assert client_public.get(f"/api/people/{person_id}").status_code == 404
